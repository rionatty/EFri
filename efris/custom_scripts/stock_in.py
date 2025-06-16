import base64
from datetime import datetime, timezone, timedelta
import frappe
import requests
import json

from efris.efris.background_tasks.encryption import encrypt_dynamic_json

# East Africa Time
eat_timezone = timezone(timedelta(hours=3))

def on_stock(doc, event):
    if not doc.custom_efris_pi:
        return

    date_str = doc.posting_date
    time_str = doc.posting_time
    datetime_combined = f"{date_str} {time_str}"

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

    stock_in_type_mapping = {
        "Import": "101",
        "Local Purchase": "102",
        "Manufacturing/Assembling": "103",
        "Opening Stock": "104",
    }
    stock_in_type = stock_in_type_mapping.get(doc.custom_stock_in_type, "")

    goods_stock_in_items = []
    for item in doc.items:
        goods_stock_in_items.append({
            "commodityGoodsId": "",
            "goodsCode": item.item_code,
            "measureUnit": item.custom_uom_code,
            "quantity": item.qty,
            "unitPrice": item.rate,
            "remarks": "",
            "fuelTankId": "",
            "lossQuantity": "",
            "originalQuantity": "",
        })

    payload = {
        "goodsStockIn": { 
            "operationType": "101",
            "supplierTin": doc.tax_id,
            "supplierName": doc.supplier_name,
            "adjustType": "",
            "remarks": "Increase Inventory",
            "stockInDate": doc.posting_date,
            "stockInType": stock_in_type,
            "productionBatchNo": "",
            "productionDate": "",
            "branchId": "",
            "invoiceNo": doc.bill_no,
            "isCheckBatchNo": "0",
            "rollBackIfError": "0",
            "goodsTypeCode": "101",
        },
        "goodsStockInItem": goods_stock_in_items,
    }

    # Encrypt and Sign
    encrypted_result = encrypt_dynamic_json(payload)
    if not encrypted_result.get("success"):
        frappe.throw(f"Encryption failed: {encrypted_result.get('error')}")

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
            "interfaceCode": "T131",
            "requestCode": "TP",
            "requestTime": datetime_combined,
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
        "returnStateInfo": {"returnCode": "", "returnMessage": ""},
    }

    def log_integration_request(status, url, headers, data, response, error=""):
        valid_statuses = ["", "Queued", "Authorized", "Completed", "Cancelled", "Failed"]
        status = status if status in valid_statuses else "Failed"
        integration_request = frappe.get_doc({
            "doctype": "Integration Request",
            "integration_type": "Remote",
            "integration_request_service": "Goods Stock Maintain",
            "is_remote_request": True,
            "method": "POST",
            "status": status,
            "url": url,
            "request_headers": json.dumps(headers, indent=4),
            "data": json.dumps(data, indent=4),
            "output": json.dumps(response, indent=4),
            "error": error,
            "execution_time": datetime.now()
        })
        integration_request.insert(ignore_permissions=True)
        frappe.db.commit()

    try:
        headers = {"Content-Type": "application/json"}
        response = requests.post(server_url, json=data_to_post, headers=headers)
        response.raise_for_status()
        response_data = response.json()

        return_message = response_data["returnStateInfo"]["returnMessage"]
        doc.custom_post_request = json.dumps(data_to_post, indent=4)
        doc.custom_response_ = json.dumps(response_data, indent=4)
        doc.custom_return_status = return_message

        if response.status_code == 200 and return_message == "SUCCESS":
            frappe.msgprint("Stock successfully recorded in EFRIS.")
            log_integration_request('Completed', server_url, headers, data_to_post, response_data)
        elif return_message == "Partial failure!":
            encoded_content = response_data["data"]["content"]
            decoded_content = base64.b64decode(encoded_content).decode("utf-8")
            erroMessage = json.loads(decoded_content)[0]["returnMessage"]
            frappe.throw(msg=erroMessage)
        else:
            log_integration_request('Failed', server_url, headers, data_to_post, response_data, return_message)
            frappe.throw(title="EFRIS API Error", msg=return_message)
            doc.docstatus = 0
            doc.save()

    except requests.exceptions.RequestException as e:
        log_integration_request('Failed', server_url, headers, data_to_post, {}, str(e))
        frappe.msgprint(f"Error making API request: {e}")
        doc.docstatus = 0
        doc.save()
