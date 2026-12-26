# Sourced by ops/deploy.sh and ops/rollback.sh: what a release replaces on the
# host outside /opt/mag-stack, as "path name-in-the-backup". One list, so that
# a rollback brings back exactly what the deploy saved.
# shellcheck shell=bash disable=SC2034
MAG_RELEASE_FILES=(
  "/etc/systemd/system/mag-120.service mag-120.service"
  "/etc/systemd/system/mag-120.service.d mag-120.service.d"
  "/etc/systemd/system/mag-browser-webrtc.service mag-browser-webrtc.service"
  "/etc/systemd/system/mag-audit-gateway.service mag-audit-gateway.service"
  "/opt/mag-audit/bin/mag-audit-gateway mag-audit-gateway.bin"
  "/usr/local/bin/magbot magbot"
  "/usr/local/sbin/magbot-agent-ctl magbot-agent-ctl"
  "/usr/local/sbin/magbot-guest-run magbot-guest-run"
  "/usr/local/sbin/magbot-netmode magbot-netmode"
  "/usr/local/sbin/mag-gitea-bot-auth mag-gitea-bot-auth"
)
# BACKUP is the directory of the deploy that is undone.
mag_restore_release_files() {
  local entry path name
  for entry in "${MAG_RELEASE_FILES[@]}"; do
    read -r path name <<< "$entry"
    if [[ -e $BACKUP/$name ]]; then rm -rf -- "$path"; cp -a -- "$BACKUP/$name" "$path"; fi
  done
}
