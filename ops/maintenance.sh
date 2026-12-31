# shellcheck shell=bash
# One open file description across installer -> deploy (including re-exec).
# The pinned supervisor takes this same lock before accepting a new job.
mag_job_lock() {
  local root=${1:-} jobs=${1:-}/var/lib/kern-lehrer/jobs
  if [[ -L $jobs ]]; then echo 'Kern jobs: indirect path' >&2; exit 75; fi
  if [[ -d $jobs ]]; then
    [[ /proc/self/fd/9 -ef $jobs ]] || exec 9<"$jobs"
    flock -n 9 && [[ /proc/self/fd/9 -ef $jobs ]] || { echo 'Kern job pending' >&2; exit 75; }
  elif [[ -e $jobs || -e $root/etc/systemd/system/mag-lehrer.service && ! -e $root/etc/mag-stack/teacher-install-hold ]]; then
    echo 'Kern jobs unavailable' >&2
    exit 75
  fi
  [[ ! -e $root/run/mag-lehrer-exclusive.json ]] || { echo 'Kern-Training aktiv' >&2; exit 75; }
}
