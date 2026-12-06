import os
import re
import io
import json
import hashlib
from datetime import datetime
from pathlib import Path

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

TARGET_VIDEO_DIR = Path("assets/videos/daily-synthesis")
TARGET_MANIFEST_PATH = Path("data/daily-synthesis.json")
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]


def get_drive_service():
    raw_creds = os.environ.get("GDRIVE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw_creds:
        raise RuntimeError("Missing GDRIVE_SERVICE_ACCOUNT_JSON secret.")
    info = json.loads(raw_creds)
    creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def parse_date_and_slug(filename: str, created_time: str):
    stem = Path(filename).stem
    m = re.search(r"(20\d{2})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})", stem)
    if m:
        yyyy, mm, dd, hh, mi, ss = m.groups()
        return f"{yyyy}-{mm}-{dd}", f"{hh}:{mi}:{ss}", None

    dt = datetime.fromisoformat(created_time.replace("Z", "+00:00"))
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S"), slug


def load_existing_manifest():
    if TARGET_MANIFEST_PATH.exists():
        with open(TARGET_MANIFEST_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "collection": "Legacy Daily Synthesis Archive",
        "attribution": "Via Gemini and Colleen Pridemore 2026.12.05",
        "count": 0,
        "total_size_mb": 0.0,
        "videos": [],
    }


def main():
    folder_id = os.environ.get("GDRIVE_FOLDER_ID", "").strip()
    if not folder_id:
        raise RuntimeError("Missing GDRIVE_FOLDER_ID secret.")

    service = get_drive_service()
    manifest = load_existing_manifest()
    videos = manifest.get("videos", [])

    known_hashes = {v["sha256_short"] for v in videos if v.get("sha256_short")}
    existing_filenames = {v["filename"] for v in videos}

    query = f"'{folder_id}' in parents and mimeType='video/mp4' and trashed=false"
    results = service.files().list(
        q=query,
        fields="files(id, name, size, createdTime, sha256Checksum)",
        pageSize=500,
    ).execute()

    drive_files = sorted(results.get("files", []), key=lambda x: x.get("name", ""))
    print(f"Found {len(drive_files)} .mp4 files in Google Drive folder.")

    TARGET_VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    added = 0

    for item in drive_files:
        drive_hash = item.get("sha256Checksum", "")
        short_hash = drive_hash[:12] if drive_hash else None

        if short_hash and short_hash in known_hashes:
            continue

        # Download to memory buffer to verify SHA-256 and write clean filename
        request = service.files().get_media(fileId=item["id"])
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()

        data = buf.getvalue()
        full_hash = hashlib.sha256(data).hexdigest()
        short_hash = full_hash[:12]

        if short_hash in known_hashes:
            print(f"  [SKIP DUPLICATE] {item['name']}")
            continue

        date_str, time_str, custom_slug = parse_date_and_slug(
            item["name"], item.get("createdTime", datetime.utcnow().isoformat() + "Z")
        )

        if custom_slug and not custom_slug.startswith("downloadfile"):
            clean_name = f"{date_str}-{custom_slug}.mp4"
        else:
            clean_name = f"{date_str}-daily-synthesis.mp4"

        # Handle multiple synthesis videos on the same date cleanly
        if clean_name in existing_filenames:
            counter = 1
            while True:
                candidate = f"{date_str}-daily-synthesis-{counter:02d}.mp4"
                if candidate not in existing_filenames:
                    clean_name = candidate
                    break
                counter += 1

        out_path = TARGET_VIDEO_DIR / clean_name
        with open(out_path, "wb") as out_f:
            out_f.write(data)

        size_mb = round(len(data) / (1024 * 1024), 2)
        videos.append({
            "date": date_str,
            "time": time_str,
            "title": f"Daily Synthesis — {date_str.replace('-', '.')}",
            "filename": clean_name,
            "src": f"./assets/videos/daily-synthesis/{clean_name}",
            "size_mb": size_mb,
            "sha256_short": short_hash,
        })

        known_hashes.add(short_hash)
        existing_filenames.add(clean_name)
        added += 1
        print(f"  [ADDED] {clean_name} ({size_mb} MB)")

    if added == 0:
        print("No new unique .mp4 files to sync.")
        return

    videos.sort(key=lambda x: (x["date"], x["time"], x["filename"]))
    total_mb = round(sum(v.get("size_mb", 0) for v in videos), 2)

    manifest["count"] = len(videos)
    manifest["total_size_mb"] = total_mb
    manifest["videos"] = videos

    TARGET_MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(TARGET_MANIFEST_PATH, "w", encoding="utf-8") as mf:
        json.dump(manifest, mf, indent=2)

    print(f"Updated manifest: {len(videos)} total videos ({total_mb} MB).")


if __name__ == "__main__":
    main()
