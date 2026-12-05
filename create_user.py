import argparse
import getpass
import hashlib
import os
import secrets
from datetime import datetime
from pymongo import MongoClient
from dotenv import load_dotenv
load_dotenv()
p=argparse.ArgumentParser(description="Create or update a ChangeFlow user")
p.add_argument("--email",required=True); p.add_argument("--name",required=True)
p.add_argument("--role",required=True,choices=["REQUESTER","MANAGER","IMPLEMENTER","ADMIN"])
p.add_argument("--department",default="Technology"); a=p.parse_args()
uri=os.environ.get("MONGODB_URI"); dbn=os.environ.get("MONGODB_DB","change_management")
iterations=int(os.environ.get("PASSWORD_ITERATIONS","600000"))
if not uri: raise SystemExit("MONGODB_URI is not configured")
pw=getpass.getpass("Password: "); confirm=getpass.getpass("Confirm password: ")
if pw!=confirm: raise SystemExit("Passwords do not match")
if len(pw)<12: raise SystemExit("Use a password of at least 12 characters")
salt=secrets.token_bytes(16); digest=hashlib.pbkdf2_hmac("sha256",pw.encode(),salt,iterations)
ph=f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"
db=MongoClient(uri,serverSelectionTimeoutMS=10000)[dbn]; email=a.email.strip().lower()
db.users.update_one({"email":email},{"$set":{"email":email,"name":a.name.strip(),"role":a.role,"department":a.department.strip(),"password_hash":ph,"active":True,"updated_at":datetime.utcnow()},"$setOnInsert":{"created_at":datetime.utcnow()}},upsert=True)
print(f"User {email} created/updated with role {a.role}")
