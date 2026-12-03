"""Execute the remote shell against fake Docker/host commands, never a daemon."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which('bash') or r'C:\Program Files\Git\bin\bash.exe'

FAKE_HOST = r'''
test() {
  case "$*" in
    '-r /home/ubuntu/'*|'-f /home/ubuntu/'*) return 0 ;;
    '-S /run/dpia-codex/bridge.sock') builtin test "$BRIDGE" = yes; return $? ;;
  esac
  builtin test "$@"
}
ss() { if builtin test "$SCENARIO" = busy; then echo occupied; fi; }
python3() {
  case "$*" in
    *'s.bind'*) builtin test "$SCENARIO" != busy ;;
    *'bindings=json.load'*) builtin test "$SCENARIO" != docker_conflict ;;
    *) return 0 ;;
  esac
}
sleep() { return 0; }
stat() { echo 612; }
sudo() {
  case "$1 $2" in
    '-n test'|'-n stat') shift; "$@" ;;
    *) return 99 ;;
  esac
}
docker() {
  printf 'DOCKER %s\n' "$*" >&2
  case "$1 $2" in
    'network inspect') return 0 ;;
    'container inspect')
      case "$SCENARIO" in owned|foreign) return 0 ;; *) return 1 ;; esac ;;
    'ps -aq') echo other-container ;;
    'inspect --format')
      case "$3" in
        *com.dpia.service*)
          if builtin test "$SCENARIO" = foreign; then echo another-project; else echo ms-dpia-agents; fi ;;
        *State.Running*) echo true ;;
        *RestartCount*) echo 0 ;;
        *Config.Image*) echo docker.io/fixture/ms202612agents:fixture-sha ;;
        *'{{.Image}}'*) echo sha256:previous ;;
        *PortBindings*) echo '{}' ;;
        *Name*) echo /unrelated ;;
        *) return 99 ;;
      esac ;;
    'pull '*) builtin test "$SCENARIO" != pull_failure ;;
    'stop '*|'rm '*|'run '*|'exec '*|'image prune') return 0 ;;
    *) return 99 ;;
  esac
}
'''


@unittest.skipUnless(Path(BASH).is_file(), 'Bash is required for deployment shell tests')
class DeploymentIsolationTests(unittest.TestCase):
    def run_deploy(self, scenario, step='Deploy only ms202612agents', bridge=False):
        workflow = yaml.safe_load((ROOT / '.github/workflows/aws.yml').read_text(encoding='utf-8'))
        steps = workflow['jobs']['deploy-to-cluster']['steps']
        script = next(entry['with']['script'] for entry in steps if entry['name'] == step)
        replacements = {
            '${{ env.DEPLOYMENT_VERSION }}': 'ms202612agents',
            '${{ env.DOCKER_IMAGE_NAME }}': 'ms202612agents',
            '${{ env.HOST_PORT }}': '8302',
            '${{ env.IMAGE_NAMESPACE }}': 'fixture',
            '${{ github.sha }}': 'fixture-sha',
        }
        for key, value in replacements.items():
            script = script.replace(key, value)
        return subprocess.run([BASH, '-s'], input=FAKE_HOST + script, text=True,
                              capture_output=True, timeout=15,
                              env={**os.environ, 'SCENARIO': scenario, 'BRIDGE': 'yes' if bridge else 'no'})

    def test_initial_deploy_only_starts_new_service(self):
        result = self.run_deploy('absent')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('run -d --name ms202612agents', result.stderr)
        self.assertNotIn('DOCKER stop ', result.stderr)
        self.assertNotIn('ms202611sb2b', result.stderr)

    def test_update_only_replaces_owned_new_container(self):
        result = self.run_deploy('owned')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('DOCKER stop ms202612agents', result.stderr)
        self.assertIn('DOCKER rm ms202612agents', result.stderr)
        self.assertNotIn('ms202611sb2b', result.stderr)

    def test_conflicts_foreign_ownership_and_failed_pull_abort_before_mutation(self):
        for scenario in ('busy', 'docker_conflict', 'foreign', 'pull_failure'):
            with self.subTest(scenario=scenario):
                result = self.run_deploy(scenario)
                self.assertNotEqual(result.returncode, 0)
                for command in ('stop', 'rm', 'run'):
                    self.assertNotIn('DOCKER ' + command + ' ', result.stderr)


    def test_bridge_mount_only_on_web_dispatcher_and_analysis_worker(self):
        web = self.run_deploy('absent', bridge=True)
        self.assertEqual(web.returncode, 0, web.stderr)
        self.assertIn('--group-add 612 --mount type=bind,src=/run/dpia-codex,dst=/run/dpia-codex,readonly', web.stderr)
        worker_step = 'Deploy isolated DPIA engine processes'
        for installed in (False, True):
            result = self.run_deploy('absent', worker_step, bridge=installed)
            self.assertEqual(result.returncode, 0, result.stderr)
            mounted = {line.split()[4] for line in result.stderr.splitlines()
                       if line.startswith('DOCKER run -d --name ') and 'src=/run/dpia-codex' in line}
            self.assertEqual(mounted, {'ms202612agents-dispatcher', 'ms202612agents-worker-scraper'}
                             if installed else set())
