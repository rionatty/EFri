import json
from datetime import datetime, timedelta, timezone
import frappe
import requests

# Import your encryption and decryption functions
from efris.efris.background_tasks.encryption import encrypt_dynamic_json
from efris.efris.background_tasks.decryption import decrypt_string

# Define the East Africa Time (EAT) timezone, which is UTC+3
eat_timezone = timezone(timedelta(hours=3))

def log_integration_request(status, url, headers, data, response, error=""):
    valid_statuses = ["", "Queued", "Authorized", "Completed", "Cancelled", "Failed"]
    status = status if status in valid_statuses else "Failed"
    
    formatted_data = json.dumps(data, indent=4)
    formatted_response = json.dumps(response, indent=4)

    integration_request = frappe.get_doc({
        "doctype": "Integration Request",
        "integration_type": "Remote",
        "method": "POST",
        "integration_request_service": "Check Tax Payer Type",
        "is_remote_request": True,
        "status": status,
        "url": url,
        "request_headers": json.dumps(headers, indent=4),
        "data": formatted_data,
        "output": formatted_response,
        "error": error,
        "execution_time": datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")
    })
    integration_request.insert(ignore_permissions=True)
    frappe.db.commit()

@frappe.whitelist()
def taxpayer_status(doc, event):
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

    # Prepare plain JSON data to be encrypted
    data_to_post = {
        "tin": doc.custom_tin,
        "commodityCategorycode": doc.custom_commodity_category_code
    }

    try:
        # Encrypt and sign the data (your custom function returns dict with encrypted_content and signature)
        encrypted_result = encrypt_dynamic_json(data_to_post)

        if not encrypted_result.get("success"):
            frappe.throw(f"Encryption failed: {encrypted_result.get('error')}")

        # Build payload with encrypted content and signature
        data = {
            "data": {
                "content": encrypted_result["encrypted_content"],
                "signature": encrypted_result["signature"],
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
                "interfaceCode": "T137",
                "requestCode": "TP",
                "requestTime": datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S"),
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

        headers = {'Content-Type': 'application/json'}
        response = requests.post(server_url, json=data, headers=headers)
        response.raise_for_status()

        response_data = response.json()
        return_message = response_data.get("returnStateInfo", {}).get("returnMessage", "")

        if response.status_code == 200 and return_message == "SUCCESS":
            encrypted_content = response_data.get("data", {}).get("content", "")
            if encrypted_content:
                # Decrypt the response content
                decrypted_string = decrypt_string(encrypted_content)
                decoded_data = json.loads(decrypted_string)

                # You can store the formatted JSON string or assign specific fields
                formatted_content = json.dumps(decoded_data, indent=4)
                doc.custom_status = formatted_content

                # Log success
                log_integration_request('Completed', server_url, headers, data, response_data)
                frappe.msgprint("Taxpayer status retrieved successfully.")
            else:
                log_integration_request('Failed', server_url, headers, data, response_data, "Missing encrypted content in response")
                frappe.throw("Missing encrypted content in response.")
        else:
            log_integration_request('Failed', server_url, headers, data, response_data, return_message)
            frappe.throw(f"Request failed: {return_message}")

    except requests.exceptions.RequestException as e:
        log_integration_request('Failed', server_url, headers, data, {}, str(e))
        frappe.throw(f"API request failed: {str(e)}")
    except Exception as e:
        log_integration_request('Failed', server_url, headers, data, {}, str(e))
        frappe.throw(f"An error occurred: {str(e)}")
