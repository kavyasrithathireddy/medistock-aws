# MediStock

MediStock is a cloud-ready medical inventory management and automated stock-monitoring application. It helps a clinic or medical centre track medicines and supplies by batch, location, quantity, reorder point and expiry date, record stock movements, and surface low-stock alerts.

## Features

- Inventory dashboard with product, unit, low-stock and upcoming-expiry metrics.
- Search and filter by category and stock/expiry status.
- Create, read, edit and delete inventory records.
- Record stock receipts and usage with a reason and an auditable movement history. Stock cannot be adjusted below zero.
- Persistent local demo mode with representative medical inventory and locally recorded SNS-style alerts.
- AWS mode using Amazon DynamoDB and Amazon SNS through Boto3's default credential provider chain.
- Responsive desktop, tablet and mobile layouts.

## Technology and architecture

- **Application:** Python, Flask, HTML, CSS and browser JavaScript.
- **AWS data:** Amazon DynamoDB inventory and stock-movement tables.
- **Notifications:** Amazon SNS low-stock notifications when an item reaches its reorder level.
- **Hosting and access:** Run Flask behind Gunicorn on Amazon EC2 with an attached IAM role / instance profile.
- **Local demo:** SQLite database at `instance/medistock.db`; starter records are read from `instance/demo_data.json` only when the inventory table is empty. Data and local notification history survive application restarts.

All backend code is in `app.py`. Local demo mode is selected by default and does not attempt AWS authentication. AWS mode is selected explicitly with `MEDISTOCK_MODE=aws`; AWS failures are returned as errors and do not silently fall back to local storage.

## Project structure

```text
medistock/
├── app.py
├── Procfile
├── requirements.txt
├── README.md
├── README_AWS.md
├── .gitignore
├── instance/
│   └── demo_data.json
├── static/
│   ├── css/style.css
│   └── js/script.js
└── templates/
    └── index.html
```

## DynamoDB design

Create the tables before starting the application in AWS mode. MediStock intentionally does not create cloud resources at runtime.

| Table | Partition key | Sort key | Purpose |
| --- | --- | --- | --- |
| `medistock-inventory` | `item_id` (String) | — | One item per record. Includes `name`, `category`, `batch_number`, `supplier`, `quantity` (Number), `reorder_level` (Number), `unit`, `expiry_date`, `location`, `created_at`, and `updated_at`. |
| `medistock-movements` | `item_id` (String) | `occurred_at` (String) | Append-only stock audit entries. Includes `movement_id`, `item_name`, `delta` (Number), `reason`, `resulting_quantity` (Number), and `created_at`. The sort-key value is an ISO timestamp followed by a unique movement ID. |

Create on-demand tables with AWS CLI (choose the same region as `AWS_REGION`):

```powershell
aws dynamodb create-table --table-name medistock-inventory --attribute-definitions AttributeName=item_id,AttributeType=S --key-schema AttributeName=item_id,KeyType=HASH --billing-mode PAY_PER_REQUEST --region ap-south-1

aws dynamodb create-table --table-name medistock-movements --attribute-definitions AttributeName=item_id,AttributeType=S AttributeName=occurred_at,AttributeType=S --key-schema AttributeName=item_id,KeyType=HASH AttributeName=occurred_at,KeyType=RANGE --billing-mode PAY_PER_REQUEST --region ap-south-1
```

Wait until both tables are `ACTIVE` before launching the app. For a larger deployment, configure DynamoDB point-in-time recovery, encryption, backups and CloudWatch alarms according to the clinic's retention and compliance requirements.

## IAM role and instance profile

Create an EC2-trusted IAM role, attach it to the instance through an instance profile, and scope this policy to the two table ARNs and the SNS topic used by this deployment. Replace the account, region, and resource names with the actual deployment values; do not add access keys to the application.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "MediStockInventoryAccess",
      "Effect": "Allow",
      "Action": [
        "dynamodb:Scan",
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:DeleteItem",
        "dynamodb:Query",
        "dynamodb:TransactWriteItems"
      ],
      "Resource": [
        "arn:aws:dynamodb:ap-south-1:123456789012:table/medistock-inventory",
        "arn:aws:dynamodb:ap-south-1:123456789012:table/medistock-movements"
      ]
    },
    {
      "Sid": "PublishMediStockLowStockAlerts",
      "Effect": "Allow",
      "Action": "sns:Publish",
      "Resource": "arn:aws:sns:ap-south-1:123456789012:medistock-alerts"
    }
  ]
}
```

The EC2 role trust policy must allow `ec2.amazonaws.com` to assume the role:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": { "Service": "ec2.amazonaws.com" },
      "Action": "sts:AssumeRole"
    }
  ]
}
```

Associate the role with an instance profile and attach that profile to the EC2 instance. Boto3 obtains temporary credentials through the default provider chain / instance metadata.

## SNS setup

1. Create an SNS standard topic (for example, `medistock-alerts`) in the application's AWS region: `aws sns create-topic --name medistock-alerts --region ap-south-1`.
2. Add and confirm the required email or other supported subscription (for example, `aws sns subscribe --topic-arn <topic-arn> --protocol email --notification-endpoint <team-email> --region ap-south-1`).
3. Set `SNS_TOPIC_ARN` to the topic ARN on the EC2 instance. Set `AWS_REGION` to the same region.
4. Confirm that the EC2 role has `sns:Publish` only for that topic.

Alerts are sent when a new item is created at or below its reorder level, or when a stock change crosses from above to at/below that level. In AWS mode, a missing topic ARN is reported as `not_configured`, and a publish/permission failure is logged and reported to the API caller; the inventory change remains saved. In local demo mode, alerts are recorded in SQLite and shown in the Activity view.

## Local installation and run

Python 3.10 or newer is required.

### Windows PowerShell

```powershell
py -3 --version
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
$env:MEDISTOCK_MODE = "demo"
python app.py
```

If the `py` launcher is unavailable, use the installed interpreter directly, for example `& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv .venv`, or install Python 3.10+ with the Python launcher / PATH option enabled.

### Linux / macOS

```bash
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
MEDISTOCK_MODE=demo python app.py
```

Open **http://127.0.0.1:5000**. Set `PORT` to use a different port. `HOST` defaults to `127.0.0.1` for local use.

## Run in AWS mode

Set the following non-secret configuration in the EC2 service environment:

| Variable | Default | Description |
| --- | --- | --- |
| `MEDISTOCK_MODE` | `demo` | Set to `aws` to use DynamoDB and SNS; no local fallback is performed. |
| `AWS_REGION` | `ap-south-1` | Region containing the tables and SNS topic. `AWS_DEFAULT_REGION` is also recognized. |
| `DYNAMODB_INVENTORY_TABLE` | `medistock-inventory` | DynamoDB inventory table. |
| `DYNAMODB_MOVEMENTS_TABLE` | `medistock-movements` | DynamoDB stock-movement table. |
| `SNS_TOPIC_ARN` | unset | Topic ARN for low-stock alerts. |
| `HOST` | `127.0.0.1` | Bind address; use `0.0.0.0` behind a firewall/reverse proxy on EC2. |
| `PORT` | `5000` | Flask/Gunicorn listening port. |

Example Linux EC2 setup after attaching the instance profile, creating the tables/topic, and checking out the project:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export MEDISTOCK_MODE=aws
export AWS_REGION=ap-south-1
export DYNAMODB_INVENTORY_TABLE=medistock-inventory
export DYNAMODB_MOVEMENTS_TABLE=medistock-movements
export SNS_TOPIC_ARN=arn:aws:sns:ap-south-1:123456789012:medistock-alerts
export HOST=127.0.0.1
export PORT=5000
.venv/bin/gunicorn --workers 2 --bind "$HOST:$PORT" app:app
```

For production, run Gunicorn under a dedicated systemd service user, place TLS termination and authenticated access control in front of the app (for example, an appropriately configured private reverse proxy / load balancer), allow only required inbound traffic in the EC2 security group, and restrict access to inventory records. This project does not implement user authentication or authorization; do not expose it directly to the public internet. Do not expose Flask's development server or debug mode to the internet. Set environment variables through the service manager / deployment system and use the EC2 instance profile for credentials.

## HTTP API

All request and response bodies use JSON except `GET /`.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Health check and active mode. |
| `GET` | `/api/dashboard` | Inventory totals, low stock, upcoming expiry and recent activity. |
| `GET` | `/api/inventory` | List inventory; optional `q`, `category`, and `status` filters. |
| `POST` | `/api/inventory` | Create a validated item. |
| `GET` | `/api/inventory/<item_id>` | Read one item. |
| `PUT` | `/api/inventory/<item_id>` | Update item fields. |
| `DELETE` | `/api/inventory/<item_id>` | Delete an item; its stock movement history is retained. |
| `POST` | `/api/inventory/<item_id>/adjust` | Add/remove stock with `{ "direction": "add"|"remove", "amount": 1, "reason": "..." }`. |
| `GET` | `/api/movements` | List latest stock movements; optional `item_id` and `limit`. |
| `GET` | `/api/notifications` | Local simulated notification log (empty in AWS mode). |

Validation errors return HTTP 400; missing records return 404; insufficient stock returns 409. AWS and persistence failures return an explicit error response and are logged by Flask.

## Tests and checks

With the virtual environment active, verify the app and API:

```powershell
python -c "from app import app; client=app.test_client(); print(client.get('/').status_code, client.get('/api/health').json, client.get('/api/inventory').status_code)"
```

Use the dashboard to add an item, adjust stock in both directions, try an adjustment larger than the available quantity, edit/delete an item, and inspect the Activity view. Restart the app and confirm demo records and notification history remain. AWS resources, IAM permissions, SNS subscriptions and delivery must be configured separately; local demo checks do not validate live AWS access.
