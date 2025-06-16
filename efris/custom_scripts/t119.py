import json
import base64
from datetime import datetime, timedelta, timezone
import frappe
import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding

# Import your encryption and decryption functions
from efris.efris.background_tasks.encryption import encrypt_dynamic_json
from efris.efris.background_tasks.decryption import decrypt_string

# Define the East Africa Time (EAT) timezone, which is UTC+3
eat_timezone = timezone(timedelta(hours=3))

def log_integration_request(status, url, headers, data, response, error=""):
    valid_statuses = ["", "Queued", "Authorized", "Completed", "Cancelled", "Failed"]
    status = status if status in valid_statuses else "Failed"
    
    # Log the request data to help with debugging
    print(f"Logging integration request: {status}, {url}, {headers}, {data}, {response}, {error}")
    
    try:
        # Create the Integration Request doc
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
        
        # Insert and commit the request to the database
        integration_request.insert(ignore_permissions=True)
        frappe.db.commit()
        
        # Log success
        print("Integration request logged successfully.")
    except Exception as e:
        # Log the error if insertion fails
        print(f"Error logging integration request: {str(e)}")
        frappe.throw(f"Error logging integration request: {str(e)}")

@frappe.whitelist
def query_tax_payer(doc, event):
    # Check if custom_retrieve_taxpayer_infor_from_ura is checked
    if not doc.custom_retrieve_taxpayer_infor_from_ura:
        return  # Skip API call if checkbox is not checked

    # Fetch the current session company
    company = frappe.defaults.get_user_default("company")
    if not company:
        frappe.throw("No default company set for the current session")

    # Fetch the Efris Settings document for the current company
    efris_settings_list = frappe.get_all("Efris Settings", filters={"custom_company": company}, limit=1)
    if not efris_settings_list:
        frappe.throw(f"No Efris Settings found for the company {company}")

    efris_settings_doc_name = efris_settings_list[0].name
    efris_settings_doc = frappe.get_doc("Efris Settings", efris_settings_doc_name)
    
    device_number = efris_settings_doc.custom_device_number
    tin = efris_settings_doc.custom_tax_payers_tin
    server_url = efris_settings_doc.custom_server_url

    # Get the current time in EAT
    current_time = datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")
    
    # Prepare data to be encrypted
    data_to_post = {
        "ninBrn": "",
        "tin": doc.tax_id
    }
    
    try:
        # Encrypt the data using your encryption function
        encrypted_result = encrypt_dynamic_json(data_to_post)

        if not encrypted_result.get("success"):
            frappe.throw(f"Encryption failed: {encrypted_result.get('error')}")

        # Build the request payload with encrypted content and signature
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

        # Make the POST request to the API
        response = requests.post(server_url, json=data, headers=headers)
        response_data = response.json()  # Directly parse JSON response

        # Access the return message from the response
        return_message = response_data["returnStateInfo"].get("returnMessage", "Unknown error")
        
        # Check for success (status code 200) and handle the response
        if response.status_code == 200 and return_message == "SUCCESS":
            # Get the response payload
            response_payload = json.dumps(response_data)
            print(response_payload)

            # Access the encoded information in the response payload from URA 
            content = response_data["data"].get("content", "")

            # Decrypt the content using your decryption function
            if content:
                # Use your custom decryption function instead of base64 decoding
                decrypted_string = decrypt_string(content)

                # Convert the decrypted string to a dictionary
                decoded_data = json.loads(decrypted_string)
                
                # Update document fields with the decrypted data
                doc.custom_business_name = decoded_data["taxpayer"].get("legalName", "")
                doc.custom_ninbrn = decoded_data["taxpayer"].get("ninBrn", "")
                doc.custom_tax_payer_type = decoded_data["taxpayer"].get("taxpayerType", "")
                doc.custom_contact_email = decoded_data["taxpayer"].get("contactEmail", "")
                doc.custom_contact_number = decoded_data["taxpayer"].get("contactNumber", "")
                doc.custom_address = decoded_data["taxpayer"].get("address", "")
                doc.custom_government_tin = decoded_data["taxpayer"].get("governmentTIN", "")
                doc.customer_name = decoded_data["taxpayer"].get("legalName", "")
                doc.name = doc.customer_name
                
                # Print the decrypted string
                print(decrypted_string)
                frappe.msgprint("Success")
                log_integration_request('Completed', server_url, headers, data, response_data)
            else:
                # If content is missing, log and proceed
                log_integration_request('Failed', server_url, headers, data, response_data, "Missing content")
                frappe.msgprint("Content not found in response")
        else:
            # Log failure and throw an exception with the return message
            log_integration_request('Failed', server_url, headers, data, response_data, return_message)
            frappe.throw(f"Oops->{return_message}")
            doc.status = 0  # Set the document status to 'Draft'
            
    except requests.exceptions.RequestException as e:
        # Handle request exceptions (e.g., network errors)
        error_msg = f"An error occurred while making the API request: {str(e)}"
        log_integration_request('Failed', server_url, headers, data, {}, error_msg)
        frappe.throw(error_msg)
        doc.docstatus = 0  # Set the document status to 'Draft'
    except Exception as e:
        # Handle encryption/decryption and other general exceptions
        error_msg = f"An error occurred: {str(e)}"
        log_integration_request('Failed', server_url, headers, data, {}, error_msg)
        frappe.throw(error_msg)
        doc.docstatus = 0  # Set the document status to 'Draft'