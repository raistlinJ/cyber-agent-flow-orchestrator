"""CLI bridge to the standalone CAF sealed case-file study."""
from pathlib import Path
import subprocess


def add_command(commands):
    cmd = commands.add_parser('case-artifact-study', help='Evaluate CAF artifacts on a sealed ScenarioForge case')
    cmd.add_argument('instance', type=Path, help='Generated scenario instance with participant and host directories')
    cmd.add_argument('--config', type=Path, required=True, help='CAF evidence-study configuration')
    cmd.add_argument('--output', type=Path, help='Study output directory (required to run)')
    cmd.add_argument('--resume', action='store_true', help='Resume from existing matching checkpoints')
    cmd.add_argument('--plan', action='store_true', help='Validate the configuration and preview the experiment')
    cmd.add_argument('--engine', type=Path, default=Path('../cyber-agent-flow'), help='CAF checkout (default ../cyber-agent-flow)')
    cmd.add_argument('--engine-python', type=Path, help='CAF Python interpreter (default ENGINE/venv/bin/python)')


def add_review_command(commands):
    cmd = commands.add_parser("register-evidence-run", help="Register a completed evidence study for one WebUI account")
    cmd.add_argument("--runs-root", type=Path, required=True)
    cmd.add_argument("--username", required=True)
    cmd.add_argument("--source", type=Path, help="Completed CAF evidence study; omit to import the registered native run")
    cmd.add_argument("--instance", type=Path, required=True)
    cmd.add_argument("--config", type=Path, required=True)
    cmd.add_argument("--engine", type=Path, default=Path("../cyber-agent-flow"))
    cmd.add_argument("--engine-python", type=Path)
    cmd.add_argument("--name")
    cmd.add_argument("--native-run", help="Completed owner-scoped execution with the same verified CORE suite")
    cmd.add_argument("--guest-instance", help="Absolute evidence case path on the registered participant")
    cmd.add_argument("--guest-config", help="Absolute trusted CAF study config on the registered participant")


def run(args):
    from cyber_agent_flow_eval.engine import resolve_engine

    root = args.engine.expanduser().resolve()
    engine = resolve_engine({'path': str(root), 'python': str(args.engine_python or root / 'venv/bin/python')}, Path.cwd())
    entry = Path(engine['path']) / 'evidence_study.py'
    if not entry.is_file():
        raise ValueError(f'CAF study entry point is missing at {entry}. Select an updated checkout with --engine.')

    command = [engine['python'], str(entry), str(args.instance.expanduser().resolve()),
               '--config', str(args.config.expanduser().resolve())]
    if args.output is not None:
        command.extend(['--output', str(args.output.expanduser().resolve())])
    if args.resume:
        command.append('--resume')
    if args.plan:
        command.append('--plan')
    status = subprocess.run(command, cwd=engine['path']).returncode
    return status if status >= 0 else 128 - status
