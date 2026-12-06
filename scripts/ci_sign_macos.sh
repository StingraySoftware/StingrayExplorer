#!/usr/bin/env bash
# Sign, notarize and staple a qualified macOS candidate on a CI runner.
#
#   scripts/ci_sign_macos.sh PYTHON APP WORK OUTPUT_ZIP
#
# PYTHON runs the repository's signing tools, APP is the qualified ad-hoc
# candidate, WORK is a new directory for the keychain, reports and staged apps,
# and OUTPUT_ZIP receives the stapled distribution archive.
#
# The credentials come from the environment, which the workflow fills from
# repository secrets:
#   MACOS_CERTIFICATE_P12       base64 of the Developer ID Application .p12
#   MACOS_CERTIFICATE_PASSWORD  its export password
#   APPLE_API_KEY_P8            contents of the App Store Connect API key (.p8)
#   APPLE_API_KEY_ID            the key ID
#   APPLE_API_ISSUER_ID         the issuer ID
#   APPLE_TEAM_ID               the ten-character Apple Team ID
#
# Every credential stays in a temporary keychain that is deleted on exit. The
# signing tools check that signing changes no payload byte of the qualified
# candidate, that Apple accepted this exact archive, and that only the ticket
# is added when stapling.
set -euo pipefail

if [ "$#" -ne 4 ]; then
  echo "usage: $0 PYTHON APP WORK OUTPUT_ZIP" >&2
  exit 2
fi
python=$1
app=$2
work=$3
output_zip=$4
for variable in MACOS_CERTIFICATE_P12 MACOS_CERTIFICATE_PASSWORD APPLE_API_KEY_P8 \
    APPLE_API_KEY_ID APPLE_API_ISSUER_ID APPLE_TEAM_ID; do
  if [ -z "${!variable:-}" ]; then
    echo "error: $variable is not set" >&2
    exit 2
  fi
done
if [ -e "$work" ]; then
  echo "error: $work already exists; use a new work directory" >&2
  exit 2
fi
if [ -e "$output_zip" ]; then
  echo "error: $output_zip already exists" >&2
  exit 2
fi

scripts=$(cd "$(dirname "$0")" && pwd)
signing=(env PYTHONDONTWRITEBYTECODE=1 "$python" "$scripts/macos_distribution_signing.py")
umask 077
mkdir -p "$work/keychain" "$work/reports"
keychain="$work/keychain/signing.keychain-db"
profile="stingray-explorer-ci"
original_keychains=()
while IFS= read -r line; do
  line="${line#"${line%%[![:space:]]*}"}"
  original_keychains+=("${line//\"/}")
done < <(security list-keychains -d user)

cleanup() {
  security list-keychains -d user -s "${original_keychains[@]}" >/dev/null 2>&1 || true
  security delete-keychain "$keychain" >/dev/null 2>&1 || true
  rm -rf "$work/keychain"
}
trap cleanup EXIT

keychain_password=$(openssl rand -hex 24)
security create-keychain -p "$keychain_password" "$keychain"
security set-keychain-settings -lut 21600 "$keychain"
security unlock-keychain -p "$keychain_password" "$keychain"
printf '%s' "$MACOS_CERTIFICATE_P12" | base64 --decode > "$work/keychain/certificate.p12"
security import "$work/keychain/certificate.p12" -k "$keychain" \
  -P "$MACOS_CERTIFICATE_PASSWORD" -T /usr/bin/codesign >/dev/null
rm -f "$work/keychain/certificate.p12"
security set-key-partition-list -S apple-tool:,apple: -s -k "$keychain_password" \
  "$keychain" >/dev/null
# codesign finds identities through the search list.
security list-keychains -d user -s "$keychain" "${original_keychains[@]}"

identities=$(security find-identity -v -p codesigning "$keychain" \
  | sed -n "s/.*\"\(Developer ID Application: .* ($APPLE_TEAM_ID)\)\"$/\1/p" | sort -u)
if [ "$(printf '%s\n' "$identities" | grep -c .)" -ne 1 ]; then
  echo "error: expected exactly one Developer ID Application identity for team $APPLE_TEAM_ID" >&2
  exit 1
fi
identity=$identities

printf '%s\n' "$APPLE_API_KEY_P8" > "$work/keychain/notary-api.p8"
xcrun notarytool store-credentials "$profile" --key "$work/keychain/notary-api.p8" \
  --key-id "$APPLE_API_KEY_ID" --issuer "$APPLE_API_ISSUER_ID" \
  --keychain "$keychain" --validate >/dev/null
rm -f "$work/keychain/notary-api.p8"

app_name=$(basename "$app")
"${signing[@]}" plan --app "$app" --report "$work/reports/signing-plan.json"
source_tree=$("$python" -c 'import json, sys; print(json.load(open(sys.argv[1]))["app_tree_sha256"])' \
  "$work/reports/signing-plan.json")

mkdir "$work/signed"
"${signing[@]}" sign --source-app "$app" --source-tree-sha256 "$source_tree" \
  --output-app "$work/signed/$app_name" --report "$work/reports/signing.json" \
  --team-id "$APPLE_TEAM_ID" --identity "$identity" --authorize-credential-use

submission="$work/notary-submission.zip"
ditto -c -k --sequesterRsrc --keepParent "$work/signed/$app_name" "$submission"
"${signing[@]}" notarize-submit --app "$work/signed/$app_name" --archive "$submission" \
  --team-id "$APPLE_TEAM_ID" --keychain-profile "$profile" --keychain "$keychain" \
  --receipt "$work/reports/notary.json" --authorize-credential-use --authorize-upload

mkdir "$work/stapled"
"${signing[@]}" staple --app "$work/signed/$app_name" --output-app "$work/stapled/$app_name" \
  --notary-receipt "$work/reports/notary.json" --team-id "$APPLE_TEAM_ID" \
  --report "$work/reports/staple.json" --authorize-apple-request

ditto -c -k --sequesterRsrc --keepParent "$work/stapled/$app_name" "$output_zip"

# Check what a user downloads: extract the final archive and assess that copy.
mkdir "$work/final-check"
ditto -x -k "$output_zip" "$work/final-check"
"${signing[@]}" verify-signature --app "$work/final-check/$app_name" \
  --team-id "$APPLE_TEAM_ID" --report "$work/reports/final-signature.json"
xcrun stapler validate "$work/final-check/$app_name"
spctl --assess --type execute --verbose=2 "$work/final-check/$app_name"
shasum -a 256 "$output_zip" | tee "$work/reports/final-archive.sha256"
