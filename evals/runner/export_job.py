"""Export the files an upgrade job wrote (its `workspace_files`) from production, for scoring with
`demo_breaks.py --candidate`. Runs the query inside the API container over SSH; prints nothing
secret, only repository file contents (public demo code).

    python evals/runner/export_job.py <job_id> <out_dir>
"""

import json
import subprocess
import sys
from pathlib import Path

HOST = "warden@warden-api.indiasouthcentral.cloudapp.azure.com"
KEY = Path.home() / ".ssh" / "warden_admin"
QUERY = (
    "import json,sys; from warden.db.sandbox import workspace_files; "
    "from warden.db.upgrade import get_upgrade_job; r = get_upgrade_job(sys.argv[1]); "
    # No single quotes: the query travels inside single quotes to the remote shell.
    'print(json.dumps(dict(files=workspace_files(sys.argv[1]), arm=r.arm if r else "warden")))'
)
# Written beside the files; demo_breaks.py labels the candidate's column with it (D-46).
META = ".warden-job.json"


def main() -> None:
    job_id, out = sys.argv[1], Path(sys.argv[2])
    cmd = ["ssh", "-i", str(KEY), "-o", "BatchMode=yes", HOST,
           f"cd /opt/warden && docker compose exec -T api python -c '{QUERY}' {job_id}"]
    data = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
    files: dict[str, str] = data["files"]
    out.mkdir(parents=True, exist_ok=True)
    (out / META).write_text(json.dumps({"job_id": job_id, "arm": data["arm"]}), encoding="utf-8")
    for path, content in files.items():
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    print(f"{len(files)} files ({data['arm']} arm) -> {out}")


if __name__ == "__main__":
    main()
