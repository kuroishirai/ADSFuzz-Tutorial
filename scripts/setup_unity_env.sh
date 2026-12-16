#!/usr/bin/env bash
# Ask for the Unity account + license serial and store them in ~/.config/adsfuzz/unity.env
# (mode 600).  The password is typed without echo and never shown on screen.
set -euo pipefail
ENV_FILE="${UNITY_ENV_FILE:-$HOME/.config/adsfuzz/unity.env}"
mkdir -p "$(dirname "$ENV_FILE")"
chmod 700 "$(dirname "$ENV_FILE")"

read -r -p "Unity のメールアドレス: " email
read -r -s -p "Unity のパスワード（入力しても表示されません）: " password; echo
read -r -p "シリアル（空欄で可。~/.config/adsfuzz/Unity_lic.ulf から自動で取り出します）: " serial

umask 077
# %q quoting: passwords with spaces, $, quotes etc. survive `source`
{
  printf 'UNITY_EMAIL=%q\n' "$email"
  printf 'UNITY_PASSWORD=%q\n' "$password"
  printf 'UNITY_SERIAL=%q\n' "$serial"
} > "$ENV_FILE"
chmod 600 "$ENV_FILE"
echo "保存しました: $ENV_FILE"
