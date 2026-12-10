"""
Trend Analysis Builder — Cloud Run web UI for generate_trend_dashboard.py

Flow:
  1. Pick a bucket (from ALLOWED_BUCKETS) and browse to a folder.
  2. Tick the daily health reports to include (or use the date-range shortcuts).
  3. Click Generate: the selected reports are copied to a temp folder, the
     existing generator runs with --local-dir, and the HTML comes back as a download.

The generator script itself is NOT modified; it is called as a subprocess.

Environment variables
  ALLOWED_BUCKETS     comma-separated bucket names shown in the UI
                      (default: db_health_check_report_store)
  GENERATOR_SCRIPT    path to the generator (default: ./generate_trend_dashboard.py)
  MAX_REPORTS         max reports per run (default: 400)
  GENERATOR_TIMEOUT   seconds before a run is killed (default: 240)
  SAVE_OUTPUT_PREFIX  if set, a copy of every generated report is also written to
                      gs://<bucket>/<SAVE_OUTPUT_PREFIX>/ (default: off)
  LOCAL_BUCKET_ROOT   dev only: read "buckets" from local folders
                      <LOCAL_BUCKET_ROOT>/<bucket>/... instead of GCS
"""

import os
import re
import sys
import shutil
import tempfile
import subprocess
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, jsonify, request, render_template, send_file, after_this_request

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ALLOWED_BUCKETS = [b.strip() for b in os.environ.get(
    "ALLOWED_BUCKETS", "db_health_check_report_store").split(",") if b.strip()]
GENERATOR_SCRIPT = os.environ.get(
    "GENERATOR_SCRIPT", os.path.join(APP_DIR, "generate_trend_dashboard.py"))
MAX_REPORTS = int(os.environ.get("MAX_REPORTS", "400"))
GENERATOR_TIMEOUT = int(os.environ.get("GENERATOR_TIMEOUT", "240"))
SAVE_OUTPUT_PREFIX = os.environ.get("SAVE_OUTPUT_PREFIX", "").strip("/")
LOCAL_BUCKET_ROOT = os.environ.get("LOCAL_BUCKET_ROOT")

# Same filename date patterns the generator understands:
#   Database_Health_Report_DD-MM-YYYY_HH-MM-SS.html  and  DD-MM-YYYY_Database_Health_Report.html
DATE_RE = re.compile(r"(\d{2})-(\d{2})-(\d{4})(?:_(\d{2})-(\d{2})-(\d{2}))?")

app = Flask(__name__)


# --------------------------------------------------------------------------- #
# Storage backends (GCS in production, local folders for development)
# --------------------------------------------------------------------------- #
class GCSBackend:
    def __init__(self):
        from google.cloud import storage
        self.client = storage.Client()

    def list_folders(self, bucket, prefix):
        it = self.client.list_blobs(bucket, prefix=prefix, delimiter="/")
        for _ in it.pages:          # prefixes are only filled after iterating pages
            pass
        return sorted(it.prefixes)

    def list_files(self, bucket, prefix, recursive):
        kwargs = {"prefix": prefix}
        if not recursive:
            kwargs["delimiter"] = "/"
        return [{"name": b.name, "size": b.size or 0, "updated": b.updated}
                for b in self.client.list_blobs(bucket, **kwargs)]

    def download(self, bucket, name, dest):
        blob = self.client.bucket(bucket).blob(name)
        blob.download_to_filename(dest)
        blob.reload()
        return blob.updated

    def upload(self, bucket, name, src):
        blob = self.client.bucket(bucket).blob(name)
        blob.upload_from_filename(src, content_type="text/html")


class LocalBackend:
    """Mirrors GCS semantics on local folders: <root>/<bucket>/<object name>."""

    def __init__(self, root):
        self.root = root

    def _p(self, bucket, name=""):
        return os.path.join(self.root, bucket, name)

    def list_folders(self, bucket, prefix):
        base = self._p(bucket, prefix)
        if not os.path.isdir(base):
            return []
        return sorted(prefix + d + "/" for d in os.listdir(base)
                      if os.path.isdir(os.path.join(base, d)))

    def list_files(self, bucket, prefix, recursive):
        base = self._p(bucket, prefix)
        out = []
        for dirpath, dirs, files in os.walk(base):
            for f in files:
                full = os.path.join(dirpath, f)
                st = os.stat(full)
                out.append({"name": os.path.relpath(full, self._p(bucket)).replace(os.sep, "/"),
                            "size": st.st_size,
                            "updated": datetime.fromtimestamp(st.st_mtime, timezone.utc)})
            if not recursive:
                break
        return out

    def download(self, bucket, name, dest):
        src = self._p(bucket, name)
        shutil.copyfile(src, dest)
        return datetime.fromtimestamp(os.path.getmtime(src), timezone.utc)

    def upload(self, bucket, name, src):
        dest = self._p(bucket, name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(src, dest)


_backend = None


def backend():
    global _backend
    if _backend is None:
        _backend = LocalBackend(LOCAL_BUCKET_ROOT) if LOCAL_BUCKET_ROOT else GCSBackend()
    return _backend


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def check_bucket(bucket):
    if bucket not in ALLOWED_BUCKETS:
        raise ValueError(f"Bucket '{bucket}' is not in ALLOWED_BUCKETS")


def clean_prefix(prefix):
    prefix = (prefix or "").lstrip("/")
    if ".." in prefix.split("/"):
        raise ValueError("Invalid folder")
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    return prefix


def report_date(name, updated):
    """Date a report the same way the generator does: filename first, then upload time."""
    m = DATE_RE.search(os.path.basename(name))
    if m:
        d, mo, y, hh, mm, ss = m.groups()
        try:
            return datetime(int(y), int(mo), int(d),
                            int(hh or 0), int(mm or 0), int(ss or 0)), "filename"
        except ValueError:
            pass
    if updated:
        return updated.astimezone().replace(tzinfo=None), "upload time"
    return None, "unknown"


def is_report(name):
    base = os.path.basename(name).lower()
    return base.endswith(".html") and "trend_analysis" not in base


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
@app.get("/")
def index():
    return render_template("index.html", buckets=ALLOWED_BUCKETS,
                           max_reports=MAX_REPORTS,
                           generator_found=os.path.isfile(GENERATOR_SCRIPT))


@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/api/folders")
def api_folders():
    try:
        bucket = request.args.get("bucket", "")
        check_bucket(bucket)
        prefix = clean_prefix(request.args.get("prefix"))
        folders = backend().list_folders(bucket, prefix)
        return jsonify({"prefix": prefix, "folders": folders})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:  # surface IAM / bucket errors in the UI
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.get("/api/reports")
def api_reports():
    try:
        bucket = request.args.get("bucket", "")
        check_bucket(bucket)
        prefix = clean_prefix(request.args.get("prefix"))
        recursive = request.args.get("recursive") == "1"
        rows = []
        for f in backend().list_files(bucket, prefix, recursive):
            if not is_report(f["name"]):
                continue
            dt, source = report_date(f["name"], f["updated"])
            m = DATE_RE.search(os.path.basename(f["name"]))
            has_time = source != "filename" or bool(m and m.group(4))
            rows.append({
                "name": f["name"],
                "file": os.path.basename(f["name"]),
                "size": f["size"],
                "date": dt.strftime("%Y-%m-%d") if dt else None,
                "time": dt.strftime("%H:%M") if dt and has_time else None,
                "date_source": source,
            })
        rows.sort(key=lambda r: (r["date"] or "", r["time"] or "", r["file"]), reverse=True)
        return jsonify({"prefix": prefix, "reports": rows})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.post("/api/generate")
def api_generate():
    data = request.get_json(silent=True) or {}
    bucket = data.get("bucket", "")
    names = data.get("reports") or []
    try:
        check_bucket(bucket)
        prefix = clean_prefix(data.get("prefix"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    if not names:
        return jsonify({"error": "Select at least one report."}), 400
    if len(names) > MAX_REPORTS:
        return jsonify({"error": f"Too many reports ({len(names)}). Limit is {MAX_REPORTS}."}), 400
    bad = [n for n in names if not (n.startswith(prefix) and is_report(n)) or ".." in n.split("/")]
    if bad:
        return jsonify({"error": f"Invalid report selection: {bad[0]}"}), 400
    if not os.path.isfile(GENERATOR_SCRIPT):
        return jsonify({"error": "generate_trend_dashboard.py is missing from the container image."}), 500

    work = tempfile.mkdtemp(prefix="trend_")

    @after_this_request
    def _cleanup(resp):
        shutil.rmtree(work, ignore_errors=True)
        return resp

    in_dir = os.path.join(work, "reports")
    os.makedirs(in_dir)

    # Copy the selected reports. Keep each object's basename (the generator dates
    # files from it); prefix duplicates from different subfolders to avoid clashes.
    try:
        plan, taken = [], set()
        for i, n in enumerate(names):
            base = os.path.basename(n)
            local = base if base not in taken else f"{i:04d}__{base}"
            taken.add(local)
            plan.append((n, local))

        def fetch_planned(p):
            name, local = p
            dest = os.path.join(in_dir, local)
            updated = backend().download(bucket, name, dest)
            if updated:  # so the generator's mtime fallback matches the upload time
                ts = updated.timestamp()
                os.utime(dest, (ts, ts))

        with ThreadPoolExecutor(max_workers=16) as ex:
            list(ex.map(fetch_planned, plan))
    except Exception as e:
        return jsonify({"error": f"Could not read reports from the bucket: {type(e).__name__}: {e}"}), 500

    # Work out the span so the generator's history window always covers it.
    dates = [d for d, _ in (report_date(os.path.join(in_dir, f), datetime.fromtimestamp(
        os.path.getmtime(os.path.join(in_dir, f)), timezone.utc)) for f in os.listdir(in_dir)) if d]
    oldest = min(dates) if dates else datetime.now()
    newest = max(dates) if dates else datetime.now()
    history_days = max(90, (datetime.now() - oldest).days + 2)

    out_file = os.path.join(work, "trend_analysis.html")
    cmd = [sys.executable, GENERATOR_SCRIPT, "--local-dir", in_dir, "--out", out_file,
           "--history-days", str(history_days)]
    try:
        proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True,
                              timeout=GENERATOR_TIMEOUT)
    except subprocess.TimeoutExpired:
        return jsonify({"error": f"Generator took longer than {GENERATOR_TIMEOUT}s. Select fewer reports."}), 504

    log = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    app.logger.info("generator exit=%s reports=%s\n%s", proc.returncode, len(names), log[-4000:])
    if proc.returncode != 0 or not os.path.isfile(out_file):
        return jsonify({"error": "The generator failed.", "log": log[-6000:]}), 500

    download_name = f"trend_analysis_{oldest:%Y%m%d}-{newest:%Y%m%d}.html"

    if SAVE_OUTPUT_PREFIX:
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backend().upload(bucket, f"{SAVE_OUTPUT_PREFIX}/{stamp}_{download_name}", out_file)
        except Exception as e:  # never block the download on the archive copy
            app.logger.warning("could not save output copy: %s", e)

    resp = send_file(out_file, mimetype="text/html", as_attachment=True,
                     download_name=download_name)
    resp.headers["X-Report-Count"] = str(len(names))
    return resp


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), debug=True)
