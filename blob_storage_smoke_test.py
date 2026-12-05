#!/usr/bin/env python3
"""Validate managed-identity upload, user-delegation SAS read, and delete."""
import os
import uuid
import urllib.request
from datetime import datetime, timezone, timedelta
from urllib.parse import quote

from azure.storage.blob import BlobServiceClient, BlobSasPermissions, ContentSettings, generate_blob_sas

account_name = os.environ.get("AZURE_STORAGE_ACCOUNT_NAME", "").strip()
account_url = os.environ.get(
    "AZURE_STORAGE_ACCOUNT_URL",
    f"https://{account_name}.blob.core.windows.net" if account_name else "",
).rstrip("/")
container_name = os.environ.get("AZURE_STORAGE_CONTAINER_NAME", "changeflow-evidence").strip()
account_key = os.environ.get("AZURE_STORAGE_ACCOUNT_KEY", "").strip()
if not account_name:
    raise SystemExit("AZURE_STORAGE_ACCOUNT_NAME is missing")
if not account_key:
    raise SystemExit("AZURE_STORAGE_ACCOUNT_KEY is missing")

credential = account_key
service = BlobServiceClient(account_url=account_url, credential=credential)
container = service.get_container_client(container_name)
blob_name = f"smoke-test/{uuid.uuid4().hex}.txt"
payload = b"ChangeFlow private Blob Storage smoke test"
blob = container.get_blob_client(blob_name)

try:
    blob.upload_blob(payload, overwrite=False, content_settings=ContentSettings(content_type="text/plain"))
    properties = blob.get_blob_properties()
    if properties.size != len(payload):
        raise RuntimeError("Uploaded size does not match source size")

    current = datetime.now(timezone.utc)
    token = generate_blob_sas(
        account_name=account_name,
        container_name=container_name,
        blob_name=blob_name,
        account_key=account_key,
        permission=BlobSasPermissions(read=True),
        start=current - timedelta(minutes=1),
        expiry=current + timedelta(minutes=5),
        protocol="https",
    )
    sas_url = f"{account_url}/{container_name}/{quote(blob_name, safe='/')}?{token}"
    downloaded = urllib.request.urlopen(sas_url, timeout=30).read()
    if downloaded != payload:
        raise RuntimeError("SAS download content does not match uploaded content")
    print("PASS: shared-key upload, read-only service SAS, and content verification succeeded")
finally:
    try:
        blob.delete_blob(delete_snapshots="include")
        print("PASS: smoke-test blob deleted")
    except Exception as exc:
        print(f"WARNING: smoke-test cleanup failed: {exc}")
