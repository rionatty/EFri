import frappe
import requests
import json
import base64
import gzip
from datetime import datetime, timedelta, timezone
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

# Timezone
eat_timezone = timezone(timedelta(hours=3))

# 🔐 Fetch AES key from cache and decode hex
def get_cached_aes_key():
    key_hex = frappe.cache().get_value("efris_cached_aes_key")
    if not key_hex:
        frappe.throw("AES key not found in cache. Run get_or_refresh_aes_key_only first.")
    try:
        key = bytes.fromhex(key_hex)
        if len(key) not in [16, 24, 32]:
            frappe.throw(f"Invalid AES key length: {len(key)} bytes")
        return key
    except Exception:
        frappe.throw("Failed to decode AES key from cache")

# 🔓 AES decryption (ECB)
def decrypt_aes_ecb(data, key):
    cipher = AES.new(key, AES.MODE_ECB)
    decrypted = cipher.decrypt(data)
    try:
        return unpad(decrypted, AES.block_size)
    except ValueError:
        return decrypted

# 🌀 Gzip decompression
def decompress_gzip(data):
    try:
        if not data.startswith(b'\x1f\x8b'):
            raise ValueError("Missing GZIP magic bytes")
        return gzip.decompress(data).decode("utf-8")
    except Exception as e:
        print("❌ GZIP Decompression Error:", e)
        return None

@frappe.whitelist()
def send_fixed_data_to_external_system():
    company = frappe.defaults.get_user_default("company")
    if not company:
        frappe.throw("No default company set for the current session")

    efris_settings_list = frappe.get_all("Efris Settings", filters={"custom_company": company}, limit=1)
    if not efris_settings_list:
        frappe.throw(f"No Efris Settings found for company {company}")

    settings = frappe.get_doc("Efris Settings", efris_settings_list[0].name)

    request_time = datetime.now(eat_timezone).strftime("%Y-%m-%d %H:%M:%S")
    url = settings.custom_server_url
    headers = {"Content-Type": "application/json"}

    # ➡ Send empty encrypted request
    data = {
        "data": {
            "content": "",
            "signature": "",
            "dataDescription": {
                "codeType": "0",
                "encryptionCode": "1",
                "zipCode": "1"
            }
        },
        "globalInfo": {
            "appId": "AP04",
            "version": "1.1.20191201",
            "dataExchangeId": "1",
            "interfaceCode": "T115",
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

    try:
        response = requests.post(url, headers=headers, json=data, timeout=30)
        response.raise_for_status()
        response_json = response.json()

        encrypted_content = response_json["data"].get("content")
        zip_code = response_json["data"]["dataDescription"].get("zipCode", "0")

        if not encrypted_content:
            frappe.throw("Missing encrypted content in response")

        print("📥 Encrypted Content (base64):", encrypted_content[:60], "...")

        # Step 1: Base64 decode (try double decode if needed)
        try:
            encrypted_bytes = base64.b64decode(encrypted_content)
            if len(encrypted_bytes) % 16 != 0:
                print("⚠️ Not block-aligned. Trying second base64 decode...")
                encrypted_bytes = base64.b64decode(encrypted_bytes)
        except Exception as e:
            frappe.throw(f"Base64 decoding failed: {e}")

        if len(encrypted_bytes) % 16 != 0:
            raise ValueError(f"Encrypted data length {len(encrypted_bytes)} is not multiple of 16")

        # Step 2: Decrypt with AES key
        aes_key = get_cached_aes_key()
        decrypted_bytes = decrypt_aes_ecb(encrypted_bytes, aes_key)

        # Step 3: Decompress if needed
        if zip_code == "1":
            decompressed_str = decompress_gzip(decrypted_bytes)
        else:
            decompressed_str = decrypted_bytes.decode("utf-8")

        if not decompressed_str:
            frappe.throw("Failed to decode or decompress response content")

        print("✅ Final Decrypted JSON String:", decompressed_str[:300], "...")
        json_data = json.loads(decompressed_str)

        # Optional: store full data
        settings.custom_uom_data = json.dumps(json_data, indent=2)
        settings.save(ignore_permissions=True)

        # ➕ Process UOMs
        for rate in json_data.get("rateUnit", []):
            uom_name = rate.get("name")
            uom_value = rate.get("value")

            if not uom_name:
                continue

            existing = frappe.get_all("UOM", filters={"uom_name": uom_name}, limit=1)
            if existing:
                doc = frappe.get_doc("UOM", existing[0].name)
                doc.custom_value = uom_value
                doc.save()
            else:
                doc = frappe.new_doc("UOM")
                doc.uom_name = uom_name
                doc.custom_value = uom_value
                doc.insert()

        return {
            "status": "success",
            "message": f"{len(json_data.get('rateUnit', []))} UOMs updated"
        }

    except Exception as e:
        frappe.throw(f"❌ Error during EFRIS response handling: {str(e)}")
