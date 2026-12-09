#!/bin/sh
set -eu

if command -v rbw >/dev/null 2>&1 &&
   config=$(rbw config show 2>/dev/null) &&
   printf '%s\n' "$config" | grep -Eq '"email"[[:space:]]*:[[:space:]]*"[^"]+"'; then
  exit 0
fi

run_step() {
  step=$1
  shift
  "$@" || {
    status=$?
    printf 'rbw setup: %s failed (exit %s)\n' "$step" "$status" >&2
    exit "$status"
  }
}

read_setting() {
  value=$1
  if [ -z "$value" ] && [ -t 0 ]; then
    printf 'Enter %s: ' "$3" >&2
    IFS= run_step "reading $2" read -r value
  fi
  if [ -z "$value" ]; then
    printf 'rbw setup: %s is required\n' "$2" >&2
    return 1
  fi
  printf '%s\n' "$value"
}

domain=$(read_setting "${VAULTWARDEN_DOMAIN:-}" VAULTWARDEN_DOMAIN 'Vaultwarden domain')
email=$(read_setting "${VAULTWARDEN_EMAIL:-}" VAULTWARDEN_EMAIL 'Vaultwarden email')

if ! command -v rbw >/dev/null 2>&1; then
  echo ":: Installing rbw..."

  platform=$(uname -s)
  if [ "$platform" = Darwin ]; then
    run_step 'brew install rbw' brew install rbw
  elif [ "$platform" = Linux ] && { [ -f /etc/arch-release ] || grep -qi 'ID=arch' /etc/os-release; }; then
    run_step 'pacman install rbw' sudo pacman -S --noconfirm rbw
  else
    printf 'rbw setup: unsupported platform (%s)\n' "$platform" >&2
    exit 1
  fi
fi

echo ":: Initializing rbw..."
run_step 'rbw config set base_url' rbw config set base_url "https://$domain"
run_step 'rbw config set email' rbw config set email "$email"
run_step 'rbw unlock' rbw unlock

echo ":: rbw setup completed."
