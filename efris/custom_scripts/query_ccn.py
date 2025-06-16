import json
import base64
from datetime import datetime, timedelta, timezone
import frappe
import requests

# Import your encryption and decryption functions from your efris background tasks
from efris.efris.background_tasks.encryption import encrypt_dynamic_json
from efris.efris.background_tasks.decryption import decrypt_string

# Define the East Africa Time (EAT) timezone (UTC+3)
eat_timezone = timezone(timedelta(hours=3))

def log_integration_request(status, url, headers, data, response, error=""):
    valid_statuses = ["", "Queued", "Authorized", "Completed", "Cancelled", "Failed"]
    status = status if status in valid_statuses else "Failed"
    
    try:
        integration_request = frappe.get_doc({
            "doctype": "Integration Request",
            "integration_type": "Remote",
            "method": "POST",
            "integration_request_service": "Query Credit Note Number",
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
    except Exception as e:
        frappe.log_error(f"Failed to log integration request: {str(e)}")

@frappe.whitelist()
def query_credit_note(custom_reference_number=None, custom_fdn=None):
    """
    Query credit note info from URA EFRIS API using encrypted payload and decrypt the response.
    """

    company = frappe.defaults.get_user_default("company")
    if not company:
        frappe.throw("No default company set for the current session")

    efris_settings_list = frappe.get_all("Efris Settings", filters={"custom_company": company}, limit=1)
    if not efris_settings_list:
        frappe.throw(f"No Efris Settings found for company {company}")

    efris_settings_doc = frappe.get_doc("Efris Settings", efris_settings_list[0].name)

    device_number = efris_settings_doc.custom_device_number
    tin = efris_settings_doc.custom_tax_payers_tin
    server_url = efris_settings_doc.custom_server_url

    current_time = datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")

    # Prepare the data payload to encrypt
    data_to_post = {
        "referenceNo": custom_reference_number or "",
        "oriInvoiceNo": custom_fdn or "",
        "invoiceNo": "",
        "combineKeywords": "",
        "approveStatus": "101,102",
        "queryType": "1",
        "invoiceApplyCategoryCode": "101,103",
        "startDate": "",
        "endDate": "",
        "pageNo": "1",
        "pageSize": "10",
        "creditNoteType": "1",
        "branchName": "",
        "sellerTinOrNin": "",
        "sellerLegalOrBusinessName": ""
    }

    try:
        # Encrypt and sign the JSON payload
        encrypted_result = encrypt_dynamic_json(data_to_post)
        if not encrypted_result.get("success"):
            frappe.throw(f"Encryption failed: {encrypted_result.get('error')}")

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
                "interfaceCode": "T111",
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
                    "operatorName": "administrator"
                }
            },
            "returnStateInfo": {
                "returnCode": "",
                "returnMessage": ""
            }
        }

        headers = {'Content-Type': "application/json"}

        # Send POST request to URA API
        response = requests.post(server_url, json=data, headers=headers)
        response_data = response.json()

        return_message = response_data.get("returnStateInfo", {}).get("returnMessage", "Unknown error")

        if response.status_code == 200 and return_message == "SUCCESS":
            encrypted_content = response_data.get("data", {}).get("content", "")
            if encrypted_content:
                # Decrypt the content using your custom decrypt function
                decrypted_string = decrypt_string(encrypted_content)
                decrypted_data = json.loads(decrypted_string)

                # Extract relevant data from decrypted payload
                credit_note_no = decrypted_data.get("records", [{}])[0].get("invoiceNo", "N/A")
                credit_note_id = decrypted_data.get("records", [{}])[0].get("id", "N/A")

                log_integration_request('Completed', server_url, headers, data, response_data)
                return {
                    "status": "success",
                    "credit_note_no": credit_note_no,
                    "id": credit_note_id
                }
            else:
                log_integration_request('Failed', server_url, headers, data, response_data, "Missing content")
                return {"status": "failed", "message": "Missing content in response"}
        else:
            log_integration_request('Failed', server_url, headers, data, response_data, return_message)
            return {"status": "failed", "message": f"API failed: {return_message}"}

    except requests.exceptions.RequestException as e:
        log_integration_request('Failed', server_url, headers, data, {}, str(e))
        return {"status": "failed", "message": str(e)}
    except Exception as e:
        log_integration_request('Failed', server_url, headers, data, {}, str(e))
        return {"status": "failed", "message": str(e)}
