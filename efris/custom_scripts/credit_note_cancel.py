import frappe
import requests
import json
from datetime import datetime, timezone, timedelta
import base64

# Import from encryption and decryption modules
from efris.efris.background_tasks.encryption import encrypt_dynamic_json
from efris.efris.background_tasks.decryption import decrypt_string

# Define the East Africa Time (EAT) timezone, which is UTC+3
eat_timezone = timezone(timedelta(hours=3))

def log_integration_request(status, url, headers, data, response, error=""):
    valid_statuses = ["", "Queued", "Authorized", "Completed", "Cancelled", "Failed"]
    status = status if status in valid_statuses else "Failed"

    integration_request = frappe.get_doc({
        "doctype": "Integration Request",
        "integration_type": "Remote",
        "method": "POST",
        "integration_request_service": "Cancellation Of Credit Note",
        "is_remote_request": True,
        "status": status,
        "url": url,
        "request_headers": json.dumps(headers),
        "data": json.dumps(data),
        "output": json.dumps(response),
        "error": error,
        "execution_time": datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")
    })
    integration_request.insert(ignore_permissions=True)
    frappe.db.commit()

@frappe.whitelist()
def on_cancel(doc, event):
    if not doc.is_return:
        return

    company = frappe.defaults.get_user_default("company")
    if not company:
        frappe.throw("No default company set for the current session")

    efris_settings_list = frappe.get_all("Efris Settings", filters={"custom_company": company}, limit=1)
    if not efris_settings_list:
        frappe.throw(f"No Efris Settings found for the company {company}")

    efris_settings_doc_name = efris_settings_list[0].name
    efris_settings_doc = frappe.get_doc("Efris Settings", efris_settings_doc_name)

    device_number = efris_settings_doc.custom_device_number
    tin = efris_settings_doc.custom_tax_payers_tin
    server_url = efris_settings_doc.custom_server_url

    cancellation_data = {
        "oriInvoiceId": doc.custom_invoice_number,
        "invoiceNo": doc.custom_credit_note_number,
        "reason": doc.custom_reason,
        "reasonCode": "103",
        "invoiceApplyCategoryCode": "104",
        "attachmentList": [
            {
                "fileName": "",
                "fileType": "",
                "fileContent": ""
            }
        ]
    }

    # Encrypt the cancellation data
    encrypted_result = encrypt_dynamic_json(cancellation_data)
    if not encrypted_result.get("success"):
        frappe.throw(f"Encryption failed: {encrypted_result.get('error')}")

    current_time = datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")

    data_to_post = {
        "data": {
            "content": encrypted_result["encrypted_content"],
            "signature": encrypted_result["signature"],
            "dataDescription": {
                "codeType": "0",
                "encryptCode": "1",
                "zipCode": "0",
            },
        },
        "globalInfo": {
            "appId": "AP04",
            "version": "1.1.20191201",
            "dataExchangeId": "9230489223014123",
            "interfaceCode": "T114",
            "requestCode": "TP",
            "requestTime": current_time,
            "responseCode": "TA",
            "userName": "admin",
            "deviceMAC": "B47720524158",
            "deviceNo": device_number,
            "tin": tin,
            "brn": "",
            "taxpayerID": "1",
            "longitude": "32.61665",
            "latitude": "0.36601",
            "agentType": "0",
            "extendField": {
                "responseDateFormat": "dd/MM/yyyy",
                "responseTimeFormat": "dd/MM/yyyy HH:mm:ss",
                "referenceNo": "24PL01000221",
                "operatorName": "administrator",
            },
        },
        "returnStateInfo": {
            "returnCode": "",
            "returnMessage": ""
        }
    }

    try:
        api_url = server_url
        headers = {"Content-Type": "application/json"}
        response = requests.post(api_url, json=data_to_post, headers=headers)
        response.raise_for_status()
        response_data = response.json()

        return_message = response_data["returnStateInfo"].get("returnMessage", "")

        if response.status_code == 200 and return_message == "SUCCESS":
            decrypted_response = decrypt_string(response_data["data"]["content"])

            frappe.msgprint("Credit Note Cancelled successfully.")
            print("Decrypted Response Content:")
            print(decrypted_response)

            log_integration_request('Completed', api_url, headers, data_to_post, response_data)
        else:
            frappe.throw(title="Oops! API Error", msg=return_message)
            doc.status = 0
            log_integration_request('Failed', api_url, headers, data_to_post, response_data, return_message)

    except requests.exceptions.RequestException as e:
        frappe.msgprint(f"Error making API request: {e}")
        doc.status = 0
        log_integration_request('Failed', api_url, headers, data_to_post, {}, str(e))
