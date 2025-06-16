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
    
    print(f"Logging integration request: {status}, {url}, {headers}, {data}, {response}, {error}")
    
    try:
        integration_request = frappe.get_doc({
            "doctype": "Integration Request",
            "integration_type": "Remote",
            "method": "POST",
            "integration_request_service": "Customer TIN Validation",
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
        print("Integration request logged successfully.")
    except Exception as e:
        print(f"Error logging integration request: {str(e)}")
        frappe.throw(f"Error logging integration request: {str(e)}")

def query_tax_payer(doc, event):
    if not doc.custom_validate_efris:
        return  # Skip if checkbox not checked

    company = frappe.defaults.get_user_default("company")
    if not company:
        frappe.throw("No default company set for the current session")

    efris_settings_list = frappe.get_all("Efris Settings", filters={"custom_company": company}, limit=1)
    if not efris_settings_list:
        frappe.throw(f"No Efris Settings found for the company {company}")

    efris_settings_doc = frappe.get_doc("Efris Settings", efris_settings_list[0].name)
    
    device_number = efris_settings_doc.custom_device_number
    tin = efris_settings_doc.custom_tax_payers_tin
    server_url = efris_settings_doc.custom_server_url

    current_time = datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")

    data_to_post = {
        "ninBrn": "",
        "tin": doc.tax_id
    }

    try:
        # Use your encryption function here instead of base64
        encrypted_result = encrypt_dynamic_json(data_to_post)
        if not encrypted_result.get("success"):
            frappe.throw(f"Encryption failed: {encrypted_result.get('error')}")

        # Build the encrypted payload with signature
        data = {
            "data": {
                "content": encrypted_result["encrypted_content"],
                "signature": encrypted_result["signature"],
                "dataDescription": {
                    "codeType": "0",
                    "encryptionCode": "1",
                    "zipCode": "0",
                },
            },
            "globalInfo": {
                "appId": "AP04",
                "version": "1.1.20191201",
                "dataExchangeId": "1",
                "interfaceCode": "T119",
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
                "extendfield": {
                    "responseDateFormat": "dd/MM/yyyy",
                    "responseTimeFormat": "dd/MM/yyyy HH:mm:ss",
                    "referenceNo": "24PL01000221",
                    "operatorName": "administrator",
                },
            },
            "returnStateInfo": {
                "returnCode": "",
                "returnMessage": ""
            },
        }

        headers = {'Content-Type': "application/json"}

        response = requests.post(server_url, json=data, headers=headers)
        response_data = response.json()

        return_message = response_data["returnStateInfo"].get("returnMessage", "Unknown error")

        if response.status_code == 200 and return_message == "SUCCESS":
            content = response_data["data"].get("content", "")

            if content:
                # Use your custom decryption function instead of base64 decode
                decrypted_string = decrypt_string(content)
                decoded_data = json.loads(decrypted_string)

                doc.supplier_name = decoded_data["taxpayer"].get("legalName", "")
                doc.name = doc.supplier_name

                print(decrypted_string)
                frappe.msgprint("Success")
                log_integration_request('Completed', server_url, headers, data, response_data)
            else:
                log_integration_request('Failed', server_url, headers, data, response_data, "Missing content")
                frappe.msgprint("Content not found in response")
        else:
            log_integration_request('Failed', server_url, headers, data, response_data, return_message)
            frappe.throw(f"Oops->{return_message}")
            doc.status = 0

    except requests.exceptions.RequestException as e:
        error_msg = f"An error occurred while making the API request: {str(e)}"
        log_integration_request('Failed', server_url, headers, data, {}, error_msg)
        frappe.throw(error_msg)
        doc.docstatus = 0
    except Exception as e:
        error_msg = f"An error occurred: {str(e)}"
        log_integration_request('Failed', server_url, headers, data, {}, error_msg)
        frappe.throw(error_msg)
        doc.docstatus = 0
