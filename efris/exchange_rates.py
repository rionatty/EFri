import json
import base64
import frappe
import requests
from datetime import datetime, timedelta, timezone

# Encryption & Decryption utilities
from efris.efris.background_tasks.encryption import encrypt_dynamic_json
from efris.efris.background_tasks.decryption import decrypt_string

# Timezone for EAT (UTC+3)
eat_timezone = timezone(timedelta(hours=3))


def log_integration_request(status, url, headers, data, response, error=""):
    """Logs Integration Request to Frappe's Integration Request doctype."""
    valid_statuses = ["", "Queued", "Authorized", "Completed", "Cancelled", "Failed"]
    status = status if status in valid_statuses else "Failed"

    try:
        frappe.get_doc({
            "doctype": "Integration Request",
            "integration_type": "Remote",
            "is_remote_request": True,
            "integration_request_service": "System Dictionary Update",
            "method": "POST",
            "status": status,
            "url": url,
            "request_headers": json.dumps(headers, indent=2),
            "data": json.dumps(data, indent=2),
            "output": json.dumps(response, indent=2),
            "error": error,
            "execution_time": datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")
        }).insert(ignore_permissions=True)
        frappe.db.commit()
    except Exception as e:
        frappe.log_error(f"Failed to log integration request: {e}", "get_exchange_rates")


def log_error(method, error_message, traceback=None):
    """Logs application errors to Error Log doctype."""
    try:
        frappe.get_doc({
            "doctype": "Error Log",
            "method": method,
            "error": error_message,
            "traceback": traceback or ""
        }).insert(ignore_permissions=True)
        frappe.db.commit()
    except Exception as e:
        frappe.log_error(f"Failed to log error: {e}", "get_exchange_rates")


@frappe.whitelist()
def get_exchange_rates():
    """
    Fetches currency exchange rates from URA using encrypted AES content and RSA signature.
    Decrypts the response and upserts to Currency Exchange doctype.
    """
    company = frappe.defaults.get_user_default("company")
    if not company:
        frappe.throw("No default company set for the current session")

    efris_settings_list = frappe.get_all("Efris Settings", filters={"custom_company": company}, limit=1)
    if not efris_settings_list:
        frappe.throw(f"No Efris Settings found for the company {company}")

    settings = frappe.get_doc("Efris Settings", efris_settings_list[0].name)

    # Current timestamp
    request_time = datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")

    # Empty payload (as required by T126)
    payload = {}

    # Encrypt and sign
    encrypted = encrypt_dynamic_json(payload)
    if not encrypted.get("success"):
        frappe.throw(f"Encryption failed: {encrypted.get('error')}")

    data = {
        "data": {
            "content": encrypted["encrypted_content"],
            "signature": encrypted["signature"],
            "dataDescription": {
                "codeType": "0",
                "encryptionCode": "1",
                "zipCode": "0"
            }
        },
        "globalInfo": {
            "appId": "AP04",
            "version": "1.1.20191201",
            "dataExchangeId": "1",
            "interfaceCode": "T126",
            "requestCode": "TP",
            "requestTime": request_time,
            "responseCode": "TA",
            "userName": "admin",
            "deviceMAC": "B47720524158",
            "deviceNo": settings.custom_device_number,
            "tin": settings.custom_tax_payers_tin,
            "brn": "",
            "taxpayerID": "1",
            "longitude": "32.61665",
            "latitude": "0.36601",
            "agentType": "0",
            "extendfield": {
                "responseDateFormat": "dd/MM/yyyy",
                "responseTimeFormat": "dd/MM/yyyy HH:mm:ss",
                "referenceNo": "24PL01000221",
                "operatorName": "administrator"
            }
        },
        "returnStateInfo": {
            "returnCode": "",
            "returnMessage": ""
        }
    }

    headers = {"Content-Type": "application/json"}

    try:
        response = requests.post(settings.custom_server_url, headers=headers, json=data)
        response.raise_for_status()
        response_json = response.json()

        return_msg = response_json["returnStateInfo"].get("returnMessage", "Unknown error")

        log_integration_request(
            "Completed" if return_msg == "SUCCESS" else "Failed",
            settings.custom_server_url, headers, data, response_json,
            "" if return_msg == "SUCCESS" else return_msg
        )

        if response.status_code == 200 and return_msg == "SUCCESS":
            encrypted_content = response_json["data"].get("content", "")
            if not encrypted_content:
                return {"status": "failed", "message": "Missing encrypted content in response"}

            decrypted_str = decrypt_string(encrypted_content)
            content_dict = json.loads(decrypted_str)

            # Save raw content for debugging or auditing
            settings.custom_exchange_rates = json.dumps(content_dict, indent=2)
            settings.save(ignore_permissions=True)

            # Process the rates
            process_exchange_rates(content_dict)

            return {"status": "success"}

        else:
            return {"status": "failed", "message": return_msg}

    except requests.RequestException as e:
        log_integration_request("Failed", settings.custom_server_url, headers, data, {}, str(e))
        log_error("get_exchange_rates", str(e))
        return {"status": "failed", "message": str(e)}
    except Exception as e:
        log_error("get_exchange_rates", str(e))
        frappe.throw(f"Error processing exchange rates: {e}")


def process_exchange_rates(content):
    """Upserts Currency Exchange data into ERPNext."""
    def upsert(rate):
        from_currency = rate.get("currency", "")
        to_currency = "UGX"
        date = rate.get("nowTime", "")
        rate_value = rate.get("rate", 0)

        if not from_currency or not date or not rate_value:
            frappe.logger().info(f"Skipping incomplete rate entry: {rate}")
            return

        if from_currency == to_currency:
            frappe.logger().info(f"Skipping same currency rate: {from_currency}")
            return

        filters = {
            "from_currency": from_currency,
            "to_currency": to_currency,
            "date": date
        }

        existing = frappe.get_all("Currency Exchange", filters=filters, limit=1)

        if existing:
            doc = frappe.get_doc("Currency Exchange", existing[0].name)
            doc.exchange_rate = rate_value
            doc.save(ignore_permissions=True)
            frappe.logger().info(f"Updated exchange rate: {from_currency} → UGX on {date}")
        else:
            doc = frappe.new_doc("Currency Exchange")
            doc.from_currency = from_currency
            doc.to_currency = to_currency
            doc.date = date
            doc.exchange_rate = rate_value
            doc.insert(ignore_permissions=True)
            frappe.logger().info(f"Inserted exchange rate: {from_currency} → UGX on {date}")

    # Handle content as list or dict
    if isinstance(content, list):
        for rate in content:
            upsert(rate)
    elif isinstance(content, dict) and "currency" in content:
        for rate in content["currency"]:
            upsert(rate)
    else:
        frappe.throw("Unexpected exchange rate response format")
