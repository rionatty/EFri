import json
from datetime import datetime, timedelta, timezone

import frappe
import requests

# AES + RSA helpers
from efris.efris.background_tasks.encryption import encrypt_dynamic_json
from efris.efris.background_tasks.decryption import decrypt_string

eat_timezone = timezone(timedelta(hours=3))

def log_integration_request(status, url, headers, data, response, error=""):
    valid_statuses = ["", "Queued", "Authorized", "Completed", "Cancelled", "Failed"]
    status = status if status in valid_statuses else "Failed"
    try:
        ir = frappe.get_doc({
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
        ir.insert(ignore_permissions=True)
        frappe.db.commit()
    except Exception as e:
        frappe.throw(f"Error logging integration request: {e}")

@frappe.whitelist()
def make_api_call(tax_id=None, **kwargs):
    """
    Fetch taxpayer info from URA EFRIS API using AES encryption + RSA signing,
    then decrypts the response and returns structured data.
    """
    # 1) Load settings
    company = frappe.defaults.get_user_default("company")
    if not company:
        frappe.throw("No default company set for the current session")

    settings_list = frappe.get_all("Efris Settings",
        filters={"custom_company": company}, limit=1)
    if not settings_list:
        frappe.throw(f"No Efris Settings found for company {company}")

    settings = frappe.get_doc("Efris Settings", settings_list[0].name)
    server_url   = settings.custom_server_url
    device_no    = settings.custom_device_number
    ur_tin       = settings.custom_tax_payers_tin
    request_time = datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")

    # 2) Encrypt & sign the payload
    payload = {"ninBrn": "", "tin": tax_id}
    enc = encrypt_dynamic_json(payload)
    if not enc.get("success"):
        frappe.throw(f"Encryption error: {enc.get('error')}")

    data = {
        "data": {
            "content":   enc["encrypted_content"],
            "signature": enc["signature"],
            "dataDescription": {"codeType":"0","encryptionCode":"1","zipCode":"0"}
        },
        "globalInfo": {
            "appId":"AP04","version":"1.1.20191201","dataExchangeId":"1",
            "interfaceCode":"T119","requestCode":"TP","requestTime":request_time,
            "responseCode":"TA","userName":"admin","deviceMAC":"B47720524158",
            "deviceNo":device_no,"tin":ur_tin,"brn":"","taxpayerID":"1",
            "longitude":"32.61665","latitude":"0.36601","agentType":"0",
            "extendfield":{
                "responseDateFormat":"dd/MM/yyyy",
                "responseTimeFormat":"dd/MM/yyyy HH:mm:ss",
                "referenceNo":"24PL01000221","operatorName":"administrator"
            }
        },
        "returnStateInfo":{"returnCode":"","returnMessage":""}
    }

    headers = {"Content-Type": "application/json"}

    try:
        # 3) Call URA API
        resp = requests.post(server_url, json=data, headers=headers)
        result = resp.json()
        msg = result["returnStateInfo"].get("returnMessage", "Unknown error")

        if resp.status_code == 200 and msg == "SUCCESS":
            enc_content = result["data"].get("content", "")
            if not enc_content:
                log_integration_request("Failed", server_url, headers, data, result, "Missing content")
                return {"status":"failed","message":"No content returned"}

            # 4) Decrypt the response
            decrypted = decrypt_string(enc_content)
            taxpayer = json.loads(decrypted).get("taxpayer", {})

            # 5) Log success
            log_integration_request("Completed", server_url, headers, data, result)

            # 6) Return structured fields
            return {
                "status":         "success",
                "customer_name":  taxpayer.get("legalName", ""),
                "business_name":  taxpayer.get("legalName", ""),
                "nin_brn":        taxpayer.get("ninBrn", ""),
                "taxpayer_type":  taxpayer.get("taxpayerType", ""),
                "contact_email":  taxpayer.get("contactEmail", ""),
                "contact_number": taxpayer.get("contactNumber", ""),
                "address":        taxpayer.get("address", ""),
                "government_tin": taxpayer.get("governmentTIN", "")
            }
        else:
            log_integration_request("Failed", server_url, headers, data, result, msg)
            return {"status":"failed","message":f"API failed: {msg}"}

    except requests.RequestException as e:
        log_integration_request("Failed", server_url, headers, data, {}, str(e))
        return {"status":"failed","message":str(e)}

    except Exception as e:
        log_integration_request("Failed", server_url, headers, data, {}, str(e))
        frappe.throw(f"Processing error: {e}")
