# MediStock on AWS Elastic Beanstalk

This guide deploys MediStock on the Elastic Beanstalk **Python on Linux** platform, with DynamoDB for inventory data and SNS for low-stock alerts. The Boto3 client uses the EC2 instance profile; do not put AWS access keys in application files or environment properties.

The default local mode remains `MEDISTOCK_MODE=demo` and keeps using SQLite. The Elastic Beanstalk environment must explicitly set `MEDISTOCK_MODE=aws` to use AWS resources.

## 1. Create the AWS resources

Use **Asia Pacific (Mumbai), `ap-south-1`** for the Elastic Beanstalk environment, both DynamoDB tables and the SNS topic. The code defaults `AWS_REGION` to `ap-south-1`, but set it explicitly on the environment.

### DynamoDB tables

The table names and keys are the defaults in `app.py`:

| Table name | Partition key | Sort key |
| --- | --- | --- |
| `medistock-inventory` | `item_id` (String) | None |
| `medistock-movements` | `item_id` (String) | `occurred_at` (String) |

The inventory table stores one item per `item_id`. The movement table uses `item_id` to query an item's stock history and a timestamp-plus-unique-ID value in `occurred_at` to sort movements. Both tables use on-demand billing in the commands below.

Create them with AWS CLI:

```powershell
aws dynamodb create-table --table-name medistock-inventory --attribute-definitions AttributeName=item_id,AttributeType=S --key-schema AttributeName=item_id,KeyType=HASH --billing-mode PAY_PER_REQUEST --region ap-south-1

aws dynamodb create-table --table-name medistock-movements --attribute-definitions AttributeName=item_id,AttributeType=S AttributeName=occurred_at,AttributeType=S --key-schema AttributeName=item_id,KeyType=HASH AttributeName=occurred_at,KeyType=RANGE --billing-mode PAY_PER_REQUEST --region ap-south-1
```

Wait for both tables to reach `ACTIVE` before deploying.

### SNS topic

Create an SNS standard topic and subscribe the inventory team:

```powershell
$topicArn = aws sns create-topic --name medistock-alerts --region ap-south-1 --query TopicArn --output text
aws sns subscribe --topic-arn $topicArn --protocol email --notification-endpoint team@example.com --region ap-south-1
```

Confirm the email subscription. Keep the resulting topic ARN for the environment configuration.

## 2. Configure IAM for the Elastic Beanstalk EC2 instances

Elastic Beanstalk has two distinct roles: its **service role** manages the environment, and the EC2 **instance profile** grants the running application access to DynamoDB and SNS. Use or create the Elastic Beanstalk service role as prompted by the console. Attach the following permissions to the EC2 instance role/profile used by this environment. Replace the account ID and SNS topic ARN with your values.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "MediStockDynamoDB",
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
      "Sid": "MediStockLowStockAlerts",
      "Effect": "Allow",
      "Action": "sns:Publish",
      "Resource": "arn:aws:sns:ap-south-1:123456789012:medistock-alerts"
    }
  ]
}
```

The EC2 role must trust `ec2.amazonaws.com` and be available as an instance profile. In the Elastic Beanstalk environment configuration, select that profile under **Security → EC2 instance profile**. Do not place access keys in the environment; Boto3 retrieves temporary credentials from the attached profile.

## 3. Prepare the application bundle

The application bundle must have `app.py`, `Procfile`, and `requirements.txt` at its root. The repository already contains the required Procfile:

```text
web: gunicorn app:app
```

Create a deployment ZIP from the project root in PowerShell:

```powershell
Compress-Archive -Path app.py,Procfile,requirements.txt,templates,static,instance\demo_data.json -DestinationPath .\medistock-eb.zip -Force
```

Do not include `.venv`, `instance\medistock.db`, or local credentials. Elastic Beanstalk installs the requirements in the Linux environment, including Gunicorn. The ZIP contains the sample JSON for local demo use; with `MEDISTOCK_MODE=aws`, the running app uses DynamoDB instead.

## 4. Create the Elastic Beanstalk environment

1. Open the AWS Console and switch to **Asia Pacific (Mumbai), `ap-south-1`**.
2. Open **Elastic Beanstalk → Applications → Create application** and name it `medistock`.
3. Create a web server environment. Choose the **Python** platform on **64bit Amazon Linux 2023** (or the current supported Python-on-Linux platform), and select a supported Python 3 version.
4. Upload `medistock-eb.zip` as the application code.
5. In the environment configuration, select the Elastic Beanstalk service role and the EC2 instance profile configured above.
6. Configure environment properties as described below, then create the environment. Use a private environment or an authenticated HTTPS gateway; this app does not implement user login.

### Environment properties

In **Configuration → Updates, monitoring, and logging / Software → Environment properties** (section names vary slightly by platform), set:

| Name | Value |
| --- | --- |
| `MEDISTOCK_MODE` | `aws` |
| `AWS_REGION` | `ap-south-1` |
| `DYNAMODB_INVENTORY_TABLE` | `medistock-inventory` |
| `DYNAMODB_MOVEMENTS_TABLE` | `medistock-movements` |
| `SNS_TOPIC_ARN` | The ARN returned when creating `medistock-alerts` |

Do not set `AWS_ACCESS_KEY_ID` or `AWS_SECRET_ACCESS_KEY`. Elastic Beanstalk's Gunicorn Procfile starts the WSGI app; the `PORT` variable is read by `app.py` for direct Flask runs, while the Elastic Beanstalk Python proxy manages the Gunicorn web process port.

## 5. Verify the deployment

1. Wait for the environment health to become **OK** in Elastic Beanstalk.
2. Open the environment URL and check `GET /api/health`; the response should include `"mode": "aws"`.
3. Add an inventory item, reload the page, and confirm the data persists. Adjust its stock and check the movement history.
4. Create an item at or below its reorder level (or lower stock across the threshold) and confirm an SNS message is delivered to the confirmed subscription.
5. If a request fails, inspect **Elastic Beanstalk → Logs → Request logs / Last 100 lines** and confirm the instance profile, region, table names and SNS topic permissions.

## 6. Keep local demo mode available

Do not change the application's default `MEDISTOCK_MODE=demo`. For local Windows development, continue to run:

```powershell
$env:MEDISTOCK_MODE = "demo"
.\.venv\Scripts\python.exe app.py
```

For local AWS integration testing, explicitly set `MEDISTOCK_MODE=aws` and use an appropriately permissioned AWS identity from Boto3's default credential chain. Never copy production credentials into the repository. Elastic Beanstalk deployment and live AWS resource access have not been exercised by this local setup.
