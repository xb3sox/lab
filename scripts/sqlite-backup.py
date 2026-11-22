import sys, os, shutil, sqlite3

src, dst = sys.argv[1], sys.argv[2]
if not os.path.exists(src):
    print(f"{os.path.basename(src)}: absent, skipped")
    sys.exit(0)
work = os.path.join(os.path.dirname(dst), "_sqlitetmp")
os.makedirs(work, exist_ok=True)
base = os.path.basename(src)

# Copy the database together with its WAL/SHM so the copy is a consistent snapshot even if the
# live process is writing. Then VACUUM INTO a single self-contained file.
for suffix in ("", "-wal", "-shm"):
    p = src + suffix
    if os.path.exists(p):
        shutil.copy2(p, os.path.join(work, base + suffix))

copy = os.path.join(work, base)
con = sqlite3.connect(copy)
try:
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute(f"VACUUM INTO '{dst}'")
    ok = con.execute("PRAGMA integrity_check").fetchone()[0]
finally:
    con.close()

shutil.rmtree(work, ignore_errors=True)
print(f"{base}: integrity={ok} -> {os.path.basename(dst)} ({os.path.getsize(dst)} bytes)")
if ok != "ok":
    sys.exit(2)
