import json
import logging
import os
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, jsonify, render_template, request


BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
MODE = os.environ.get("MEDISTOCK_MODE", "demo").strip().lower()
if MODE not in {"demo", "aws"}:
    raise ValueError("MEDISTOCK_MODE must be either 'demo' or 'aws'.")

DB_PATH = Path(os.environ.get("MEDISTOCK_DB_PATH", str(INSTANCE_DIR / "medistock.db")))
INVENTORY_TABLE = os.environ.get("DYNAMODB_INVENTORY_TABLE", "medistock-inventory")
MOVEMENTS_TABLE = os.environ.get("DYNAMODB_MOVEMENTS_TABLE", "medistock-movements")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()
AWS_REGION = os.environ.get("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION", "ap-south-1"))
PORT = int(os.environ.get("PORT", "5000"))
MAX_STOCK_QUANTITY = 1_000_000_000

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False
app.logger.setLevel(logging.INFO)


class StorageError(Exception):
    """An expected persistence or AWS service failure."""


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def db_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_demo_store():
    INSTANCE_DIR.mkdir(parents=True, exist_ok=True)
    with db_connection() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                item_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                batch_number TEXT NOT NULL,
                supplier TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                reorder_level INTEGER NOT NULL CHECK (reorder_level >= 0),
                unit TEXT NOT NULL,
                expiry_date TEXT NOT NULL,
                location TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS movements (
                movement_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                item_name TEXT NOT NULL,
                delta INTEGER NOT NULL,
                reason TEXT NOT NULL,
                resulting_quantity INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS movements_created_at_idx
                ON movements(created_at DESC);
            CREATE INDEX IF NOT EXISTS movements_item_id_idx ON movements(item_id);
            CREATE TABLE IF NOT EXISTS notifications (
                notification_id TEXT PRIMARY KEY,
                subject TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        count = connection.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
        seeded = connection.execute(
            "SELECT 1 FROM app_state WHERE key = 'demo_seeded'"
        ).fetchone()
        if count == 0 and not seeded:
            seed_path = INSTANCE_DIR / "demo_data.json"
            with seed_path.open(encoding="utf-8") as seed_file:
                sample_items = json.load(seed_file)
            connection.executemany(
                """
                INSERT INTO inventory (
                    item_id, name, category, batch_number, supplier, quantity,
                    reorder_level, unit, expiry_date, location, created_at, updated_at
                ) VALUES (
                    :item_id, :name, :category, :batch_number, :supplier, :quantity,
                    :reorder_level, :unit, :expiry_date, :location, :created_at, :updated_at
                )
                """,
                sample_items,
            )
        connection.execute(
            "INSERT OR IGNORE INTO app_state (key, value) VALUES ('demo_seeded', '1')"
        )


def aws_resources():
    session = boto3.session.Session(region_name=AWS_REGION)
    dynamodb = session.resource("dynamodb")
    return dynamodb.Table(INVENTORY_TABLE), dynamodb.Table(MOVEMENTS_TABLE), session.client("sns")


def convert_aws_item(item):
    if not item:
        return None
    normalized = dict(item)
    for field in ("quantity", "reorder_level"):
        if field in normalized:
            normalized[field] = int(normalized[field])
    return normalized


def list_inventory():
    if MODE == "demo":
        with db_connection() as connection:
            rows = connection.execute("SELECT * FROM inventory ORDER BY name COLLATE NOCASE").fetchall()
            return [dict(row) for row in rows]
    inventory_table, _, _ = aws_resources()
    items = []
    scan_args = {}
    while True:
        result = inventory_table.scan(**scan_args)
        items.extend(convert_aws_item(item) for item in result.get("Items", []))
        last_key = result.get("LastEvaluatedKey")
        if not last_key:
            break
        scan_args["ExclusiveStartKey"] = last_key
    return sorted(items, key=lambda item: item["name"].casefold())


def get_inventory_item(item_id):
    if MODE == "demo":
        with db_connection() as connection:
            row = connection.execute(
                "SELECT * FROM inventory WHERE item_id = ?", (item_id,)
            ).fetchone()
            return dict(row) if row else None
    inventory_table, _, _ = aws_resources()
    return convert_aws_item(inventory_table.get_item(Key={"item_id": item_id}).get("Item"))


def create_inventory_item(item):
    if MODE == "demo":
        with db_connection() as connection:
            connection.execute(
                """
                INSERT INTO inventory (
                    item_id, name, category, batch_number, supplier, quantity,
                    reorder_level, unit, expiry_date, location, created_at, updated_at
                ) VALUES (
                    :item_id, :name, :category, :batch_number, :supplier, :quantity,
                    :reorder_level, :unit, :expiry_date, :location, :created_at, :updated_at
                )
                """,
                item,
            )
        return
    inventory_table, _, _ = aws_resources()
    inventory_table.put_item(
        Item=item,
        ConditionExpression="attribute_not_exists(item_id)",
    )


def update_inventory_item(item):
    if MODE == "demo":
        with db_connection() as connection:
            cursor = connection.execute(
                """
                UPDATE inventory SET
                    name = :name, category = :category, batch_number = :batch_number,
                    supplier = :supplier, quantity = :quantity, reorder_level = :reorder_level,
                    unit = :unit, expiry_date = :expiry_date, location = :location,
                    updated_at = :updated_at
                WHERE item_id = :item_id
                """,
                item,
            )
            if cursor.rowcount == 0:
                return False
        return True
    inventory_table, _, _ = aws_resources()
    inventory_table.put_item(
        Item=item,
        ConditionExpression="attribute_exists(item_id)",
    )
    return True


def delete_inventory_item(item_id):
    if MODE == "demo":
        with db_connection() as connection:
            cursor = connection.execute("DELETE FROM inventory WHERE item_id = ?", (item_id,))
            return cursor.rowcount > 0
    inventory_table, _, _ = aws_resources()
    result = inventory_table.delete_item(
        Key={"item_id": item_id},
        ConditionExpression="attribute_exists(item_id)",
        ReturnValues="ALL_OLD",
    )
    return bool(result.get("Attributes"))


def adjust_stock(item_id, delta, reason):
    movement = {
        "movement_id": str(uuid.uuid4()),
        "item_id": item_id,
        "delta": delta,
        "reason": reason,
        "created_at": utc_now(),
    }
    if MODE == "demo":
        connection = db_connection()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM inventory WHERE item_id = ?", (item_id,)
            ).fetchone()
            if not row:
                connection.rollback()
                return None, "not_found"
            item = dict(row)
            quantity = item["quantity"] + delta
            if quantity < 0:
                connection.rollback()
                return None, "insufficient_stock"
            connection.execute(
                "UPDATE inventory SET quantity = ?, updated_at = ? WHERE item_id = ?",
                (quantity, movement["created_at"], item_id),
            )
            movement.update(
                item_name=item["name"],
                resulting_quantity=quantity,
            )
            connection.execute(
                """
                INSERT INTO movements
                    (movement_id, item_id, item_name, delta, reason, resulting_quantity, created_at)
                VALUES
                    (:movement_id, :item_id, :item_name, :delta, :reason, :resulting_quantity, :created_at)
                """,
                movement,
            )
            connection.commit()
            item["quantity"] = quantity
            item["updated_at"] = movement["created_at"]
            return item, movement
        except sqlite3.Error:
            connection.rollback()
            raise
        finally:
            connection.close()

    inventory_table, movements_table, _ = aws_resources()
    item = get_inventory_item(item_id)
    if not item:
        return None, "not_found"
    update_expression = "SET #quantity = #quantity + :delta, #updated_at = :updated_at"
    expression_values = {
        ":delta": delta,
        ":updated_at": movement["created_at"],
        ":expected": item["quantity"],
    }
    condition = "attribute_exists(#item_id) AND #quantity = :expected"
    if delta < 0:
        update_expression = "SET #quantity = #quantity - :amount, #updated_at = :updated_at"
        expression_values = {
            ":amount": abs(delta),
            ":updated_at": movement["created_at"],
            ":expected": item["quantity"],
        }
        condition += " AND quantity >= :amount"
    movement.update(
        item_name=item["name"],
        resulting_quantity=item["quantity"] + delta,
        occurred_at=movement["created_at"] + "#" + movement["movement_id"],
    )
    try:
        inventory_table.meta.client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": INVENTORY_TABLE,
                        "Key": {"item_id": {"S": item_id}},
                        "UpdateExpression": update_expression,
                        "ConditionExpression": condition,
                        "ExpressionAttributeNames": {
                            "#item_id": "item_id",
                            "#quantity": "quantity",
                            "#updated_at": "updated_at",
                        },
                        "ExpressionAttributeValues": {
                            key: (
                                {"N": str(value)}
                                if key in {":delta", ":amount", ":expected"}
                                else {"S": value}
                            )
                            for key, value in expression_values.items()
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": MOVEMENTS_TABLE,
                        "Item": {
                            key: (
                                {"N": str(value)}
                                if key in {"delta", "resulting_quantity"}
                                else {"S": str(value)}
                            )
                            for key, value in movement.items()
                        },
                    }
                },
            ]
        )
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        if code == "TransactionCanceledException":
            fresh = get_inventory_item(item_id)
            if not fresh:
                return None, "not_found"
            if delta < 0 and fresh["quantity"] < abs(delta):
                return None, "insufficient_stock"
            if fresh["quantity"] != item["quantity"]:
                return None, "conflict"
        raise
    item["quantity"] += delta
    item["updated_at"] = movement["created_at"]
    return item, movement


def list_movements(item_id=None, limit=100):
    if MODE == "demo":
        with db_connection() as connection:
            if item_id:
                rows = connection.execute(
                    "SELECT * FROM movements WHERE item_id = ? ORDER BY created_at DESC LIMIT ?",
                    (item_id, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM movements ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(row) for row in rows]
    _, movements_table, _ = aws_resources()
    if item_id:
        result = movements_table.query(
            KeyConditionExpression=Key("item_id").eq(item_id),
            ScanIndexForward=False,
            Limit=limit,
        )
        items = result.get("Items", [])
    else:
        items = []
        scan_args = {}
        while len(items) < limit:
            result = movements_table.scan(**scan_args)
            items.extend(result.get("Items", []))
            last_key = result.get("LastEvaluatedKey")
            if not last_key:
                break
            scan_args["ExclusiveStartKey"] = last_key
    for item in items:
        for field in ("delta", "resulting_quantity"):
            if field in item:
                item[field] = int(item[field])
    return sorted(items, key=lambda item: item["created_at"], reverse=True)[:limit]


def send_low_stock_notification(item):
    subject = "MediStock low stock: " + item["name"]
    message = (
        f"{item['name']} ({item['batch_number']}) has {item['quantity']} {item['unit']} remaining; "
        f"the reorder level is {item['reorder_level']}."
    )
    if MODE == "demo":
        notification = {
            "notification_id": str(uuid.uuid4()),
            "subject": subject,
            "message": message,
            "created_at": utc_now(),
        }
        with db_connection() as connection:
            connection.execute(
                """
                INSERT INTO notifications (notification_id, subject, message, created_at)
                VALUES (:notification_id, :subject, :message, :created_at)
                """,
                notification,
            )
        app.logger.info("Local SNS simulation: %s — %s", subject, message)
        return {"status": "simulated", "notification_id": notification["notification_id"]}
    if not SNS_TOPIC_ARN:
        app.logger.warning("Low-stock alert was not sent: SNS_TOPIC_ARN is not configured.")
        return {"status": "not_configured", "message": "Set SNS_TOPIC_ARN to enable alerts."}
    try:
        _, _, sns = aws_resources()
        response = sns.publish(TopicArn=SNS_TOPIC_ARN, Subject=subject[:100], Message=message)
        return {"status": "sent", "message_id": response["MessageId"]}
    except (ClientError, BotoCoreError) as error:
        app.logger.error("SNS low-stock notification failed: %s", error)
        return {"status": "failed", "message": "Inventory was saved, but SNS delivery failed."}


def list_notifications(limit=25):
    if MODE != "demo":
        return []
    with db_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM notifications ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]


def validate_item_payload(payload, existing=None):
    if not isinstance(payload, dict):
        return None, "A JSON object is required."
    existing = existing or {}
    fields = ("name", "category", "batch_number", "supplier", "unit", "expiry_date", "location")
    item = {}
    for field in fields:
        value = payload.get(field, existing.get(field, ""))
        if not isinstance(value, str):
            return None, f"{field.replace('_', ' ').capitalize()} must be text."
        value = value.strip()
        if not value:
            return None, f"{field.replace('_', ' ').capitalize()} is required."
        if len(value) > 120:
            return None, f"{field.replace('_', ' ').capitalize()} must be 120 characters or fewer."
        item[field] = value
    for field in ("quantity", "reorder_level"):
        value = payload.get(field, existing.get(field, 0))
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < 0
            or value > MAX_STOCK_QUANTITY
        ):
            return None, f"{field.replace('_', ' ').capitalize()} must be a whole number from 0 to {MAX_STOCK_QUANTITY}."
        item[field] = value
    try:
        date.fromisoformat(item["expiry_date"])
    except ValueError:
        return None, "Expiry date must use YYYY-MM-DD format."
    return item, None


@app.errorhandler(StorageError)
def handle_storage_error(error):
    app.logger.error("Storage operation failed: %s", error)
    return jsonify(error="Storage service is unavailable. Check the application logs and AWS permissions."), 503


@app.errorhandler(ClientError)
def handle_aws_client_error(error):
    app.logger.error("AWS service request failed: %s", error)
    return jsonify(error="AWS request failed. Verify the instance role, table configuration, and service availability."), 503


@app.errorhandler(BotoCoreError)
def handle_aws_connection_error(error):
    app.logger.error("AWS connection failed: %s", error)
    return jsonify(error="Could not connect to AWS. Verify the region and instance network configuration."), 503


@app.errorhandler(sqlite3.Error)
def handle_sqlite_error(error):
    app.logger.error("Local database request failed: %s", error)
    return jsonify(error="The local inventory database could not complete the request."), 500


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/health")
def health():
    return jsonify(status="ok", mode=MODE)


@app.get("/api/inventory")
def inventory_collection():
    items = list_inventory()
    query = request.args.get("q", "").strip().casefold()
    category = request.args.get("category", "").strip().casefold()
    status = request.args.get("status", "").strip().casefold()
    if status and status not in {"low", "expiring", "expired", "healthy"}:
        return jsonify(error="Status must be low, expiring, expired, or healthy."), 400
    today = date.today().isoformat()
    filtered = []
    for item in items:
        if query and not any(
            query in str(item[field]).casefold()
            for field in ("name", "category", "batch_number", "supplier", "location")
        ):
            continue
        if category and item["category"].casefold() != category:
            continue
        expired = item["expiry_date"] < today
        low_stock = item["quantity"] <= item["reorder_level"]
        if status == "low" and not low_stock:
            continue
        if status == "expiring" and not (
            today <= item["expiry_date"] <= (date.today() + timedelta(days=45)).isoformat()
        ):
            continue
        if status == "expired" and not expired:
            continue
        if status == "healthy" and (expired or low_stock):
            continue
        filtered.append(item)
    return jsonify(items=filtered, mode=MODE)


@app.post("/api/inventory")
def create_inventory():
    payload, error = validate_item_payload(request.get_json(silent=True))
    if error:
        return jsonify(error=error), 400
    now = utc_now()
    item = {
        "item_id": str(uuid.uuid4()),
        **payload,
        "created_at": now,
        "updated_at": now,
    }
    create_inventory_item(item)
    notification = None
    if item["quantity"] <= item["reorder_level"]:
        notification = send_low_stock_notification(item)
    return jsonify(item=item, notification=notification), 201


@app.get("/api/inventory/<item_id>")
def inventory_detail(item_id):
    item = get_inventory_item(item_id)
    if not item:
        return jsonify(error="Inventory item not found."), 404
    return jsonify(item=item)


@app.put("/api/inventory/<item_id>")
def update_inventory(item_id):
    existing = get_inventory_item(item_id)
    if not existing:
        return jsonify(error="Inventory item not found."), 404
    payload, error = validate_item_payload(request.get_json(silent=True), existing)
    if error:
        return jsonify(error=error), 400
    item = {**existing, **payload, "updated_at": utc_now()}
    if not update_inventory_item(item):
        return jsonify(error="Inventory item not found."), 404
    notification = None
    if item["quantity"] <= item["reorder_level"] and existing["quantity"] > existing["reorder_level"]:
        notification = send_low_stock_notification(item)
    return jsonify(item=item, notification=notification)


@app.delete("/api/inventory/<item_id>")
def delete_inventory(item_id):
    if not delete_inventory_item(item_id):
        return jsonify(error="Inventory item not found."), 404
    return jsonify(message="Inventory item deleted.")


@app.post("/api/inventory/<item_id>/adjust")
def inventory_adjustment(item_id):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(error="A JSON object is required."), 400
    direction = payload.get("direction")
    amount = payload.get("amount")
    reason = payload.get("reason", "")
    if direction not in {"add", "remove"}:
        return jsonify(error="Direction must be 'add' or 'remove'."), 400
    if (
        isinstance(amount, bool)
        or not isinstance(amount, int)
        or amount <= 0
        or amount > MAX_STOCK_QUANTITY
    ):
        return jsonify(error=f"Amount must be a whole number from 1 to {MAX_STOCK_QUANTITY}."), 400
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 120:
        return jsonify(error="Reason is required and must be 120 characters or fewer."), 400
    existing = get_inventory_item(item_id)
    if not existing:
        return jsonify(error="Inventory item not found."), 404
    if direction == "add" and existing["quantity"] + amount > MAX_STOCK_QUANTITY:
        return jsonify(error=f"Stock quantity cannot exceed {MAX_STOCK_QUANTITY}."), 400
    delta = amount if direction == "add" else -amount
    item, result = adjust_stock(item_id, delta, reason.strip())
    if result == "not_found":
        return jsonify(error="Inventory item not found."), 404
    if result == "insufficient_stock":
        return jsonify(error="Stock adjustment would result in a negative quantity."), 409
    if result == "conflict":
        return jsonify(error="Another stock adjustment occurred at the same time. Refresh and retry."), 409
    notification = None
    if item["quantity"] <= item["reorder_level"] and existing["quantity"] > existing["reorder_level"]:
        notification = send_low_stock_notification(item)
    return jsonify(item=item, movement=result, notification=notification)


@app.get("/api/movements")
def movement_collection():
    item_id = request.args.get("item_id")
    try:
        limit = min(max(int(request.args.get("limit", "100")), 1), 250)
    except ValueError:
        return jsonify(error="Limit must be a number between 1 and 250."), 400
    return jsonify(movements=list_movements(item_id, limit), mode=MODE)


@app.get("/api/notifications")
def notification_collection():
    return jsonify(notifications=list_notifications(), mode=MODE)


@app.get("/api/dashboard")
def dashboard():
    items = list_inventory()
    today = date.today()
    soon = (today + timedelta(days=45)).isoformat()
    movements = list_movements(limit=8)
    low_stock = [item for item in items if item["quantity"] <= item["reorder_level"]]
    expiring = [
        item for item in items
        if today.isoformat() <= item["expiry_date"] <= soon
    ]
    return jsonify(
        mode=MODE,
        metrics={
            "products": len(items),
            "units": sum(item["quantity"] for item in items),
            "low_stock": len(low_stock),
            "expiring": len(expiring),
        },
        low_stock=low_stock[:5],
        expiring=expiring[:5],
        recent_movements=movements,
        notifications=list_notifications(5),
    )


if MODE == "demo":
    initialize_demo_store()


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=PORT,
        debug=os.environ.get("FLASK_DEBUG", "").lower() == "true",
    )
