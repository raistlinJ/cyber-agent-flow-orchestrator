"""Exercise the orchestrator-to-CAF process boundary without a model server."""
import json
import sys

from cyber_agent_flow_orchestrator.__main__ import main


def make_engine(root):
    root.mkdir()
    (root / 'mcp_client.py').write_text(
        'class MCPSession:\n    def __init__(self, allowed_tools, guidance_text, reveal_network_policy): pass\n'
    )
    for name in ('mcp_kali.py', 'session_logger.py'):
        (root / name).touch()
    (root / 'evidence_study.py').write_text(
        'import json, os, sys\n'
        'print(json.dumps([sys.argv[1:], os.getcwd(), os.getenv("CAF_BRIDGE_TEST")]))\n'
        'sys.exit(7)\n'
    )


def test_delegates_separate_arguments_and_exit_status(tmp_path, monkeypatch, capfd):
    engine = tmp_path / 'CAF checkout'
    make_engine(engine)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('CAF_BRIDGE_TEST', 'inherited')
    instance = 'case $(literal)'
    config = 'config with spaces.json'
    output = 'output; echo injected'
    args = ['case-artifact-study', instance, '--config', config, '--output', output, '--resume',
            '--engine', engine.name, '--engine-python', sys.executable]
    assert main(args) == 7
    argv, cwd, marker = json.loads(capfd.readouterr().out)
    assert argv == [str(tmp_path / instance), '--config', str(tmp_path / config), '--output', str(tmp_path / output), '--resume']
    assert cwd == str(engine)
    assert marker == 'inherited'


def test_plan_forwards_without_requiring_output(tmp_path, capfd):
    engine = tmp_path / 'CAF'
    make_engine(engine)
    args = ['case-artifact-study', 'case', '--config', 'config.json', '--plan',
            '--engine', str(engine), '--engine-python', sys.executable]
    assert main(args) == 7
    argv, _, _ = json.loads(capfd.readouterr().out)
    assert '--plan' in argv and '--output' not in argv and '--resume' not in argv
    (engine / 'evidence_study.py').unlink()
    assert main(args) == 2
    assert 'CAF study entry point is missing' in capfd.readouterr().err
