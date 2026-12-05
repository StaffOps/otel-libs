# Runs the Python smoke program once per combination (inside python-smoke).
# The program is testing/k8s/images/python-smoke.py (mounted by
# docker-compose.yml), the one the Kubernetes smoke Job runs: same markers as
# the Go, Node and .NET smoke programs (demo DE12, 2026-11-27).
set -e
. ./combos.sh
cp -r /src/python /work && cd /work
# The helper core only (no extras: the smoke needs no AWS/Redis/SQL).
pip install -q .
echo "$COMBOS" | while IFS='|' read -r name envs; do
  # Bounded run (60 s, as run-go.sh): a hung export must not hang the job.
  # shellcheck disable=SC2086 # $envs is a list of VAR=value words
  env OTEL_SERVICE_NAME="e2e-python-$name" OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=DEV OTEL_METRIC_EXPORT_INTERVAL=1000 \
    OTEL_HELPER_METRICS_PORT=0 $envs \
    timeout 60 python /smoke/python-smoke.py || echo "python-smoke[$name] exited $? (see smoke.sh expectations)"
done
