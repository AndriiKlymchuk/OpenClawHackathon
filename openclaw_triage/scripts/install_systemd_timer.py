#!/usr/bin/env python3
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = PROJECT_ROOT.parent
TEMPLATE_DIR = PROJECT_ROOT / "deploy" / "systemd"
SERVICE_TEMPLATE = TEMPLATE_DIR / "openclaw-triage-sync.service.template"
TIMER_TEMPLATE = TEMPLATE_DIR / "openclaw-triage-sync.timer.template"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render and optionally install a user-level systemd service+timer for the one-shot sync job."
    )
    parser.add_argument("--install-dir", default="~/.config/systemd/user")
    parser.add_argument("--unit-name", default="openclaw-triage-sync")
    parser.add_argument("--on-calendar", default="*:0/5")
    parser.add_argument("--env-file")
    parser.add_argument("--set-env", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--working-directory", default=str(REPO_ROOT))
    parser.add_argument("--python-bin", default=sys.executable)
    parser.add_argument("--enable", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def render_template(path: Path, replacements: dict[str, str]) -> str:
    text = path.read_text(encoding="utf-8")
    for key, value in replacements.items():
        text = text.replace(f"{{{{{key}}}}}", value)
    return text


def systemd_quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def render_env_block(*, env_file: Path | None, env_pairs: list[str]) -> str:
    lines: list[str] = []
    if env_file is not None:
        lines.append(f"EnvironmentFile={env_file}")
    for pair in env_pairs:
        if "=" not in pair:
            raise SystemExit(f"Expected KEY=VALUE for --set-env, got: {pair!r}")
        key, value = pair.split("=", 1)
        key = key.strip()
        if not key:
            raise SystemExit(f"Expected KEY=VALUE for --set-env, got: {pair!r}")
        lines.append(f'Environment="{key}={systemd_quote(value)}"')
    return "\n".join(lines)


def redact_env_pairs(env_pairs: list[str]) -> list[str]:
    redacted: list[str] = []
    for pair in env_pairs:
        if "=" not in pair:
            redacted.append(pair)
            continue
        key, value = pair.split("=", 1)
        if "TOKEN" in key or key.endswith("_API_KEY"):
            value = "__REDACTED__"
        redacted.append(f"{key}={value}")
    return redacted


def main() -> int:
    args = parse_args()
    install_dir = Path(args.install_dir).expanduser()
    env_file = Path(args.env_file).expanduser().resolve() if args.env_file else None
    working_directory = Path(args.working_directory).expanduser().resolve()
    python_bin = Path(args.python_bin).expanduser().resolve()
    sync_script = (PROJECT_ROOT / "scripts" / "sync_server.py").resolve()

    replacements = {
        "WORKING_DIRECTORY": str(working_directory),
        "ENV_BLOCK": render_env_block(env_file=env_file, env_pairs=args.set_env),
        "PYTHON_BIN": str(python_bin),
        "SYNC_SCRIPT": str(sync_script),
        "ON_CALENDAR": args.on_calendar,
        "UNIT_NAME": args.unit_name,
    }

    service_text = render_template(SERVICE_TEMPLATE, replacements)
    timer_text = render_template(TIMER_TEMPLATE, replacements)

    service_path = install_dir / f"{args.unit_name}.service"
    timer_path = install_dir / f"{args.unit_name}.timer"

    if args.dry_run:
        preview_replacements = dict(replacements)
        preview_replacements["ENV_BLOCK"] = render_env_block(
            env_file=env_file,
            env_pairs=redact_env_pairs(args.set_env),
        )
        preview_service_text = render_template(SERVICE_TEMPLATE, preview_replacements)
        print(f"# would write {service_path}")
        print(preview_service_text.strip())
        print()
        print(f"# would write {timer_path}")
        print(timer_text.strip())
        return 0

    if env_file is not None and not env_file.exists():
        raise SystemExit(f"Environment file not found: {env_file}")

    install_dir.mkdir(parents=True, exist_ok=True)
    service_path.write_text(service_text, encoding="utf-8")
    timer_path.write_text(timer_text, encoding="utf-8")

    print(f"Wrote {service_path}")
    print(f"Wrote {timer_path}")

    if not args.enable:
        print("Timer not enabled automatically. Run:")
        print("  systemctl --user daemon-reload")
        print(f"  systemctl --user enable --now {args.unit_name}.timer")
        return 0

    systemctl = shutil.which("systemctl")
    if not systemctl:
        raise SystemExit("systemctl not found; units were written but could not be enabled automatically.")

    subprocess.run([systemctl, "--user", "daemon-reload"], check=True)
    subprocess.run([systemctl, "--user", "enable", "--now", f"{args.unit_name}.timer"], check=True)
    print(f"Enabled {args.unit_name}.timer")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
