#!/usr/bin/env bash
# Operacions manuals sobre un entorn desplegat: canviar un feature flag o tornar a la imatge
# anterior. Només valida les entrades i crida deploy.py al servidor, que pren el mateix lock
# que els desplegaments.
set -euo pipefail
for name in DEPLOY_HOST DEPLOY_USER DEPLOY_PORT DEPLOY_KNOWN_HOSTS DEPLOY_SSH_KEY OPERATION DEPLOY_ENVIRONMENT; do
  [[ -n "${!name:-}" ]] || { echo "::error::Missing $name"; exit 1; }
done
[[ "$DEPLOY_HOST" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]]
[[ "$DEPLOY_USER" =~ ^[a-z_][a-z0-9_-]*$ ]]
[[ "$DEPLOY_PORT" =~ ^[0-9]{1,5}$ ]]
(( 10#$DEPLOY_PORT >= 1 && 10#$DEPLOY_PORT <= 65535 ))
case "$DEPLOY_ENVIRONMENT" in
  production) remote_command="python3 /app/fintech/deploy.py" ;;
  staging) remote_command="python3 /app/fintech-staging/deploy.py" ;;
  *) echo "::error::Unknown DEPLOY_ENVIRONMENT"; exit 1 ;;
esac
case "$OPERATION" in
  flag)
    # Mateixes regles que deploy.py; a més, el flag ha d'existir al codi d'aquesta revisió.
    [[ "${FLAG_NAME:-}" =~ ^[a-z][a-z0-9_]{0,63}$ ]] || { echo "::error::Invalid flag name"; exit 1; }
    [[ "${FLAG_VALUE:-}" =~ ^(on|off|developers|default|100|[1-9]?[0-9])$ ]] || { echo "::error::Invalid flag value"; exit 1; }
    grep -q "name=\"$FLAG_NAME\"" app/core/feature_flags.py || { echo "::error::Unknown flag $FLAG_NAME"; exit 1; }
    remote_args="flag '$FLAG_NAME' '$FLAG_VALUE' --environment $DEPLOY_ENVIRONMENT"
    summary="Flag: $FLAG_NAME = $FLAG_VALUE"
    ;;
  rollback)
    [[ "${COMPONENT:-}" =~ ^(backend|frontend)$ ]] || { echo "::error::Invalid component"; exit 1; }
    remote_args="rollback $COMPONENT --environment $DEPLOY_ENVIRONMENT"
    summary="Rollback of $COMPONENT to its previous image"
    if [[ "${RESTORE_DATABASE:-false}" == true ]]; then
      # Data written since the deployment is lost: only the backend, and only with the environment typed.
      [[ "$COMPONENT" == backend ]] || { echo "::error::Only the backend has a database to restore"; exit 1; }
      [[ "${CONFIRM:-}" == "$DEPLOY_ENVIRONMENT" ]] || { echo "::error::Type the environment name in «confirm» to restore the database"; exit 1; }
      remote_args="rollback $COMPONENT --restore-database --environment $DEPLOY_ENVIRONMENT"
      summary="Rollback of $COMPONENT to its previous image, database restored to before that deployment"
    fi
    ;;
  *) echo "::error::Unknown OPERATION"; exit 1 ;;
esac
umask 077
ssh_dir=$(mktemp -d "$RUNNER_TEMP/fintech-ssh.XXXXXX")
trap 'rm -f -- "$ssh_dir/key" "$ssh_dir/known_hosts"; rmdir -- "$ssh_dir"' EXIT
printf '%s\n' "$DEPLOY_SSH_KEY" | tr -d '\r' > "$ssh_dir/key"
printf '%s\n' "$DEPLOY_KNOWN_HOSTS" | tr -d '\r' > "$ssh_dir/known_hosts"
unset DEPLOY_SSH_KEY
ssh-keygen -y -P '' -f "$ssh_dir/key" > /dev/null
ssh -F /dev/null -T -p "$DEPLOY_PORT" -i "$ssh_dir/key" \
  -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none \
  -o StrictHostKeyChecking=yes -o UpdateHostKeys=no \
  -o "UserKnownHostsFile=$ssh_dir/known_hosts" -o GlobalKnownHostsFile=/dev/null \
  -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
  "$DEPLOY_USER@$DEPLOY_HOST" "$remote_command $remote_args" < /dev/null
printf '### Operation verified\nEnvironment: %s\n%s\nRequested by: %s\n' \
  "$DEPLOY_ENVIRONMENT" "$summary" "${GITHUB_ACTOR:-unknown}" >> "$GITHUB_STEP_SUMMARY"
