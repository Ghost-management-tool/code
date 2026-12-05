#!/usr/bin/env python3
"""One-time migration of legacy DocumentDB attachment binaries to private Azure Blob Storage."""
import argparse
import os
import re
import uuid
from datetime import datetime, timezone

from azure.storage.blob import BlobServiceClient, ContentSettings
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv()


def safe_filename(filename):
    name = os.path.basename(filename or "evidence")
    stem, dot, extension = name.rpartition(".")
    if not dot:
        stem, extension = name, "bin"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._") or "evidence"
    extension = re.sub(r"[^A-Za-z0-9]+", "", extension).lower() or "bin"
    return f"{stem[:80]}.{extension[:10]}"


def main():
    parser = argparse.ArgumentParser(description="Migrate ChangeFlow evidence from DocumentDB to private Blob Storage")
    parser.add_argument("--dry-run", action="store_true", help="List eligible records without uploading")
    parser.add_argument("--limit", type=int, default=0, help="Maximum records to process; 0 means all")
    parser.add_argument(
        "--remove-binary-after-verify",
        action="store_true",
        help="Remove file_content immediately after Blob upload and size verification",
    )
    parser.add_argument(
        "--cleanup-migrated-binaries",
        action="store_true",
        help="Verify already-migrated blobs and remove their remaining file_content fields",
    )
    args = parser.parse_args()

    mongo_uri = os.environ.get("MONGODB_URI", "")
    database_name = os.environ.get("MONGODB_DB", "change_management")
    account_name = os.environ.get("AZURE_STORAGE_ACCOUNT_NAME", "").strip()
    account_url = os.environ.get(
        "AZURE_STORAGE_ACCOUNT_URL",
        f"https://{account_name}.blob.core.windows.net" if account_name else "",
    ).rstrip("/")
    container_name = os.environ.get("AZURE_STORAGE_CONTAINER_NAME", "changeflow-evidence").strip()
    account_key = os.environ.get("AZURE_STORAGE_ACCOUNT_KEY", "").strip()
    if not mongo_uri:
        raise SystemExit("MONGODB_URI is missing")
    if not account_name or not account_url:
        raise SystemExit("AZURE_STORAGE_ACCOUNT_NAME is missing")
    if not account_key:
        raise SystemExit("AZURE_STORAGE_ACCOUNT_KEY is missing")

    db = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)[database_name]
    blob_service = BlobServiceClient(
        account_url=account_url,
        credential=account_key,
    )
    container = blob_service.get_container_client(container_name)

    if args.cleanup_migrated_binaries:
        cleanup_query = {
            "storage_type": "AZURE_BLOB",
            "blob_name": {"$exists": True, "$ne": ""},
            "file_content": {"$exists": True, "$ne": b""},
        }
        cleanup_cursor = db.attachments.find(cleanup_query).sort("created_at", 1)
        if args.limit > 0:
            cleanup_cursor = cleanup_cursor.limit(args.limit)
        cleaned = cleanup_failed = 0
        for attachment in cleanup_cursor:
            try:
                blob = container.get_blob_client(attachment["blob_name"])
                properties = blob.get_blob_properties()
                payload = attachment.get("file_content") or b""
                if properties.size != len(payload):
                    raise RuntimeError(f"size verification failed: blob={properties.size}, source={len(payload)}")
                if not args.dry_run:
                    db.attachments.update_one(
                        {"_id": attachment["_id"]},
                        {"$unset": {"file_content": ""}, "$set": {"blob_binary_cleaned_at": datetime.now(timezone.utc).replace(tzinfo=None)}},
                    )
                cleaned += 1
            except Exception as exc:
                cleanup_failed += 1
                print(f"FAILED cleanup {attachment.get('_id')}: {type(exc).__name__}: {exc}")
        print(f"Cleanup completed. eligible={cleaned + cleanup_failed}, cleaned={cleaned}, failed={cleanup_failed}, dry_run={args.dry_run}")
        raise SystemExit(1 if cleanup_failed else 0)

    query = {
        "file_content": {"$exists": True, "$ne": b""},
        "$or": [
            {"storage_type": {"$exists": False}},
            {"storage_type": {"$ne": "AZURE_BLOB"}},
        ],
    }
    cursor = db.attachments.find(query).sort("created_at", 1)
    if args.limit > 0:
        cursor = cursor.limit(args.limit)

    processed = migrated = failed = 0
    for attachment in cursor:
        processed += 1
        request_no = attachment.get("request_no", "UNKNOWN")
        source = (attachment.get("evidence_source") or attachment.get("uploaded_role") or "REQUESTER").upper()
        filename = safe_filename(attachment.get("original_filename"))
        payload = attachment.get("file_content") or b""
        blob_name = f"{source.lower()}/{request_no}/{uuid.uuid4().hex}-{filename}"
        print(f"[{processed}] {request_no} {filename} -> {blob_name} ({len(payload)} bytes)")
        if args.dry_run:
            continue
        try:
            blob = container.get_blob_client(blob_name)
            blob.upload_blob(
                payload,
                overwrite=False,
                content_settings=ContentSettings(content_type=attachment.get("content_type") or "application/octet-stream"),
                metadata={"request_no": request_no, "evidence_source": source},
                max_concurrency=2,
            )
            properties = blob.get_blob_properties()
            if properties.size != len(payload):
                blob.delete_blob(delete_snapshots="include")
                raise RuntimeError(f"size verification failed: blob={properties.size}, source={len(payload)}")

            update = {
                "$set": {
                    "storage_type": "AZURE_BLOB",
                    "storage_account": account_name,
                    "container_name": container_name,
                    "blob_name": blob_name,
                    "blob_migrated_at": datetime.now(timezone.utc).replace(tzinfo=None),
                }
            }
            if args.remove_binary_after_verify:
                update["$unset"] = {"file_content": ""}
            db.attachments.update_one({"_id": attachment["_id"]}, update)
            migrated += 1
        except Exception as exc:
            failed += 1
            print(f"FAILED {attachment.get('_id')}: {type(exc).__name__}: {exc}")

    print(f"Completed. eligible={processed}, migrated={migrated}, failed={failed}, dry_run={args.dry_run}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
