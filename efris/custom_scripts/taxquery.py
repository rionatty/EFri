import json
import base64
from datetime import datetime, timedelta, timezone
import frappe
import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding

# Import from your encryption module
from efris.efris.background_tasks.encryption import encrypt_dynamic_json
from efris.efris.background_tasks.decryption import decrypt_string

eat_timezone = timezone(timedelta(hours=3))

def log_integration_request(status, url, headers, data, response, error=""):
    valid_statuses = ["", "Queued", "Authorized", "Completed", "Cancelled", "Failed"]
    status = status if status in valid_statuses else "Failed"
    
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
    except Exception as e:
        frappe.throw(f"Error logging integration request: {str(e)}")

@frappe.whitelist()
def query_tax_payer(doc, event):
    if not doc.custom_retrieve_taxpayer_infor_from_ura:
        return

    company = frappe.defaults.get_user_default("company")
    if not company:
        frappe.throw("No default company set for the current session")

    efris_settings = frappe.get_all("Efris Settings", filters={"custom_company": company}, limit=1)
    if not efris_settings:
        frappe.throw(f"No Efris Settings found for the company {company}")
    
    settings = frappe.get_doc("Efris Settings", efris_settings[0].name)
    
    json_data = {
        "ninBrn": "",
        "tin": doc.tax_id
    }

    # Use proper encryption and signature
    encrypted_result = encrypt_dynamic_json(json_data)
    if not encrypted_result.get("success"):
        frappe.throw(f"Encryption failed: {encrypted_result.get('error')}")

    request_time = datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")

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
                "operatorName": "administrator",
            },
        },
        "returnStateInfo": {
            "returnCode": "",
            "returnMessage": ""
        },
    }
    print(data)
    headers = {'Content-Type': "application/json"}
    try:
        response = requests.post(settings.custom_server_url, json=data, headers=headers)
        response_data = response.json()

        message = response_data["returnStateInfo"].get("returnMessage", "Unknown error")
        if response.status_code == 200 and message == "SUCCESS":
            content = response_data["data"].get("content")
            if content:
                decrypted_string = decrypt_string(content)
                decoded_data = json.loads(decrypted_string)

                taxpayer = decoded_data.get("taxpayer", {})
                doc.custom_business_name = taxpayer.get("legalName", "")
                doc.custom_ninbrn = taxpayer.get("ninBrn", "")
                doc.custom_tax_payer_type = taxpayer.get("taxpayerType", "")
                doc.custom_contact_email = taxpayer.get("contactEmail", "")
                doc.custom_contact_number = taxpayer.get("contactNumber", "")
                doc.custom_address = taxpayer.get("address", "")
                doc.custom_government_tin = taxpayer.get("governmentTIN", "")
                doc.customer_name = taxpayer.get("legalName", "")
                doc.name = doc.customer_name

                log_integration_request('Completed', settings.custom_server_url, headers, data, response_data)
                frappe.msgprint("Success")
            else:
                log_integration_request('Failed', settings.custom_server_url, headers, data, response_data, "Missing content")
                frappe.msgprint("No content found in URA response")
        else:
            log_integration_request('Failed', settings.custom_server_url, headers, data, response_data, message)
            frappe.throw(f"Oops -> {message}")
    except requests.exceptions.RequestException as e:
        error_msg = f"Network error: {str(e)}"
        log_integration_request('Failed', settings.custom_server_url, headers, data, {}, error_msg)
        frappe.throw(error_msg)
