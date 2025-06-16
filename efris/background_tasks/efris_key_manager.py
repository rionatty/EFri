import base64
import json
import os
import requests
from datetime import datetime
import frappe
from frappe import cache, throw
from cryptography.hazmat.primitives.serialization import pkcs12, Encoding, PrivateFormat, NoEncryption
from cryptography.hazmat.backends import default_backend
from Crypto.Cipher import PKCS1_v1_5
from Crypto.PublicKey import RSA
import binascii

API_BASE_URL = "https://efristest.ura.go.ug/efrisws/ws/taapp/getInformation"
CACHE_KEY_AES = "efris_cached_aes_key"
PFX_PASSWORD = b"0772835195"

@frappe.whitelist()
def resolve_file_path(file_url):
    if not file_url:
        frappe.throw("No file URL provided")
    
    # Handle different Frappe file URL formats
    if file_url.startswith('/private/files/'):
        # Direct private file path
        file_name = file_url.split("/")[-1]
        file_path = os.path.join(frappe.get_site_path("private", "files"), file_name)
    elif file_url.startswith('/files/'):
        # Public file path
        file_name = file_url.split("/")[-1]
        file_path = os.path.join(frappe.get_site_path("public", "files"), file_name)
    else:
        # Assume it's just a filename or relative path
        file_name = file_url.split("/")[-1]
        # Try private files first
        file_path = os.path.join(frappe.get_site_path("private", "files"), file_name)
        if not os.path.exists(file_path):
            # Try public files as fallback
            file_path = os.path.join(frappe.get_site_path("public", "files"), file_name)
    
    print(f"🔍 Looking for file at: {file_path}")
    print(f"📂 Site path: {frappe.get_site_path()}")
    print(f"📁 Private files directory: {frappe.get_site_path('private', 'files')}")
    
    # List files in private directory for debugging
    private_dir = frappe.get_site_path("private", "files")
    if os.path.exists(private_dir):
        files_in_dir = os.listdir(private_dir)
        print(f"📋 Files in private directory: {files_in_dir}")
    
    if not os.path.exists(file_path):
        frappe.throw(f"Private key file not found at: {file_path}")
    
    return file_path

@frappe.whitelist()
def get_private_key(pfx_path, password):
    with open(pfx_path, 'rb') as f:
        pfx_data = f.read()
    
    password_bytes = password if isinstance(password, bytes) else password.encode('utf-8')
    pfx = pkcs12.load_key_and_certificates(pfx_data, password_bytes, default_backend())
    private_key = pfx[0]
    
    if not private_key:
        raise Exception("Private key extraction failed")
    
    return private_key

@frappe.whitelist()
def get_AES_key(passwordDes_b64, private_key):
    """
    Decrypt AES key from passwordDes:
    1. Base64 decode passwordDes
    2. RSA decrypt with private key
    3. Base64 decode the result
    4. Return as hex string
    """
    # Step 1: Base64 decode the passwordDes
    passwordDes_encrypted = base64.b64decode(passwordDes_b64)
    print(f"🔓 Step 1: passwordDes decoded, length: {len(passwordDes_encrypted)} bytes")
    
    # Step 2: RSA decrypt using private key
    pkey_str = private_key.private_bytes(
        encoding=Encoding.PEM,
        format=PrivateFormat.PKCS8,
        encryption_algorithm=NoEncryption()
    )
    
    cipher = PKCS1_v1_5.new(RSA.import_key(pkey_str))
    aes_key_b64 = cipher.decrypt(passwordDes_encrypted, None)
    
    if not aes_key_b64:
        raise Exception("Failed to decrypt AES key")
    
    print(f"🔓 Step 2: RSA decrypted, length: {len(aes_key_b64)} bytes")
    
    # Step 3: Base64 decode the decrypted result to get raw AES key
    aes_key_raw = base64.b64decode(aes_key_b64)
    print(f"🔓 Step 3: Final AES key decoded, length: {len(aes_key_raw)} bytes")
    
    # Step 4: Convert to hex string
    aes_key_hex = binascii.hexlify(aes_key_raw).decode('utf-8')
    print(f"🔓 Step 4: AES key in hex: {aes_key_hex}")
    
    return aes_key_hex

@frappe.whitelist()
def make_t104_api_call(device_number, tin):
    current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    payload = {
        "data": {
            "content": "",
            "signature": "",
            "dataDescription": {
                "codeType": "0",
                "encryptCode": "1",
                "zipCode": "0"
            }
        },
        "globalInfo": {
            "appId": "AP04",
            "version": "1.1.20191201",
            "dataExchangeId": "9230489223014123",
            "interfaceCode": "T104",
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
                "operatorName": "administrator"
            }
        },
        "returnStateInfo": {
            "returnCode": "",
            "returnMessage": ""
        }
    }
    
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json"
    }
    
    response = requests.post(API_BASE_URL, json=payload, headers=headers, timeout=30)
    
    print("📡 Response Status:", response.status_code)
    print("📨 Raw Response JSON:", response.text)
    
    if response.status_code != 200:
        raise Exception(f"T104 API call failed with status {response.status_code}")
    
    content = response.json().get("data", {}).get("content")
    if not content:
        raise Exception("Missing encrypted content in T104 response")
    
    return json.loads(base64.b64decode(content).decode())

@frappe.whitelist()
def get_or_refresh_aes_key_only():
    try:
        cached_key = cache().get_value(CACHE_KEY_AES)
        if cached_key:
            print("🔐 Cached AES Key (hex):", cached_key)
            return {
                "success": True,
                "aes_key": cached_key,
                "cached": True
            }
        
        # Directly fetch Efris Settings
        company = frappe.defaults.get_user_default("company")
        if not company:
            throw("No default company set for the current session")
        
        settings = frappe.get_doc("Efris Settings", {"custom_company": company})
        
        if not settings.custom_private_key_:
            throw("Private key file not configured in EFRIS Settings")
        
        file_path = resolve_file_path(settings.custom_private_key_)
        private_key = get_private_key(file_path, PFX_PASSWORD)
        
        t104_response = make_t104_api_call(settings.custom_device_number, settings.custom_tax_payers_tin)
        
        password_des = t104_response.get("passowrdDes")
        if not password_des:
            raise Exception("Missing passwordDes in T104 response")
        
        # Get AES key in hex format
        aes_key_hex = get_AES_key(password_des, private_key)
        
        # Cache the hex key
        cache().set_value(CACHE_KEY_AES, aes_key_hex, expires_in_sec=86400)
        
        print("🔐 New AES Key (hex):", aes_key_hex)
        
        return {
            "success": True,
            "aes_key": aes_key_hex,
            "cached": False
        }
        
    except Exception as e:
        frappe.log_error(f"Error in get_or_refresh_aes_key_only: {str(e)}")
        return {
            "success": False,
            "error": str(e),
            "message": "Failed to retrieve AES key"
        }

@frappe.whitelist()
def test_efris_complete_flow():
    """
    Complete EFRIS test function - call this from bench console
    Usage: frappe.call('your_module.your_file.test_efris_complete_flow')
    """
    print("=" * 80)
    print("🚀 STARTING EFRIS COMPLETE FLOW TEST")
    print("=" * 80)
    
    try:
        # Step 1: Get company and settings
        print("\n📋 STEP 1: Loading EFRIS Settings...")
        company = frappe.defaults.get_user_default("company")
        if not company:
            print("❌ Error: No default company set")
            return {"success": False, "error": "No default company"}
        
        print(f"✅ Company: {company}")
        
        settings = frappe.get_doc("Efris Settings", {"custom_company": company})
        print(f"✅ EFRIS Settings loaded for company: {settings.custom_company}")
        print(f"   - Device Number: {settings.custom_device_number}")
        print(f"   - TIN: {settings.custom_tax_payers_tin}")
        print(f"   - Private Key File: {settings.custom_private_key_}")
        
        # Step 2: Resolve file path with comprehensive debugging
        print("\n📁 STEP 2: Resolving Private Key File Path...")
        if not settings.custom_private_key_:
            print("❌ Error: No private key file configured")
            return {"success": False, "error": "No private key file"}
        
        print(f"   - Raw file URL from settings: '{settings.custom_private_key_}'")
        
        # Let's try multiple approaches to find the file
        file_path = None
        possible_paths = []
        
        # Extract filename
        file_name = settings.custom_private_key_.split("/")[-1]
        print(f"   - Extracted filename: '{file_name}'")
        
        # Try different possible locations
        site_path = frappe.get_site_path()
        print(f"   - Site path: {site_path}")
        
        possible_paths = [
            os.path.join(site_path, "private", "files", file_name),
            os.path.join(site_path, "public", "files", file_name),
            os.path.join(site_path, settings.custom_private_key_.lstrip('/')),
            os.path.join(site_path, "private", settings.custom_private_key_.lstrip('/')),
        ]
        
        print("   - Trying these paths:")
        for i, path in enumerate(possible_paths, 1):
            print(f"     {i}. {path}")
            if os.path.exists(path):
                file_path = path
                print(f"     ✅ Found at location {i}!")
                break
            else:
                print(f"     ❌ Not found")
        
        # List what's actually in the private files directory
        private_dir = os.path.join(site_path, "private", "files")
        if os.path.exists(private_dir):
            files_in_private = os.listdir(private_dir)
            print(f"   - Files in private/files: {files_in_private}")
        else:
            print("   - Private files directory doesn't exist!")
        
        # List what's in public files directory too
        public_dir = os.path.join(site_path, "public", "files")
        if os.path.exists(public_dir):
            files_in_public = os.listdir(public_dir)
            print(f"   - Files in public/files: {files_in_public}")
        
        if not file_path:
            error_msg = f"Private key file '{file_name}' not found in any of these locations: {possible_paths}"
            print(f"❌ Error: {error_msg}")
            return {"success": False, "error": error_msg}
        
        print(f"✅ Private key file path resolved: {file_path}")
        print(f"   - File exists: {os.path.exists(file_path)}")
        print(f"   - File size: {os.path.getsize(file_path)} bytes")
        
        # Step 3: Load private key
        print("\n🔑 STEP 3: Loading Private Key from PFX...")
        private_key = get_private_key(file_path, PFX_PASSWORD)
        print("✅ Private key loaded successfully")
        print(f"   - Key type: {type(private_key)}")
        print(f"   - Key size: {private_key.key_size} bits")
        
        # Step 4: Make T104 API call
        print("\n📡 STEP 4: Making T104 API Call...")
        print(f"   - API URL: {API_BASE_URL}")
        print(f"   - Device Number: {settings.custom_device_number}")
        print(f"   - TIN: {settings.custom_tax_payers_tin}")
        
        t104_response = make_t104_api_call(settings.custom_device_number, settings.custom_tax_payers_tin)
        print("✅ T104 API call successful")
        print(f"   - Response keys: {list(t104_response.keys())}")
        
        # Step 5: Extract passwordDes
        print("\n🔐 STEP 5: Extracting passwordDes...")
        password_des = t104_response.get("passowrdDes")
        if not password_des:
            print("❌ Error: Missing passwordDes in response")
            return {"success": False, "error": "Missing passwordDes"}
        
        print("✅ passwordDes extracted")
        print(f"   - passwordDes (first 50 chars): {password_des[:50]}...")
        print(f"   - passwordDes length: {len(password_des)}")
        
        # Step 6: Decrypt AES key (now returns hex)
        print("\n🔓 STEP 6: Decrypting AES Key...")
        aes_key_hex = get_AES_key(password_des, private_key)
        print("✅ AES key decrypted successfully")
        print(f"   - AES Key (hex): {aes_key_hex}")
        print(f"   - AES Key length: {len(aes_key_hex)} hex chars ({len(aes_key_hex)//2} bytes)")
        
        # Step 7: Cache the key
        print("\n💾 STEP 7: Caching AES Key...")
        cache().set_value(CACHE_KEY_AES, aes_key_hex, expires_in_sec=86400)
        print("✅ AES key cached for 24 hours")
        
        # Step 8: Verify cache
        print("\n🔍 STEP 8: Verifying Cache...")
        cached_key = cache().get_value(CACHE_KEY_AES)
        if cached_key == aes_key_hex:
            print("✅ Cache verification successful")
        else:
            print("❌ Cache verification failed")
        
        print("\n" + "=" * 80)
        print("🎉 EFRIS COMPLETE FLOW TEST - SUCCESS!")
        print("=" * 80)
        
        return {
            "success": True,
            "company": company,
            "device_number": settings.custom_device_number,
            "tin": settings.custom_tax_payers_tin,
            "private_key_path": file_path,
            "aes_key": aes_key_hex,
            "t104_response": t104_response,
            "password_des": password_des,
            "cached": True
        }
        
    except Exception as e:
        print(f"\n❌ ERROR: {str(e)}")
        print("=" * 80)
        print("💥 EFRIS COMPLETE FLOW TEST - FAILED!")
        print("=" * 80)
        frappe.log_error(f"EFRIS Complete Flow Test Error: {str(e)}")
        return {
            "success": False,
            "error": str(e)
        }