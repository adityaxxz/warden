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
    "print(json.dumps(workspace_files(sys.argv[1])))"
)


def main() -> None:
    job_id, out = sys.argv[1], Path(sys.argv[2])
    cmd = ["ssh", "-i", str(KEY), "-o", "BatchMode=yes", HOST,
           f"cd /opt/warden && docker compose exec -T api python -c '{QUERY}' {job_id}"]
    files: dict[str, str] = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
    for path, content in files.items():
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    print(f"{len(files)} files -> {out}")


if __name__ == "__main__":
    main()
