#!/bin/sh
# Makes the certificates that let administrators log in from the internet (docs/CLIENT_CERTIFICATES.md).
# Run it on your own computer, not on the server: the folder holds the private key that signs certificates.
#
#   admin-cert.sh DIR init                     once per site
#   admin-cert.sh DIR issue USERNAME DEVICE    one per administrator's device; asks for a password for the .p12 file
#   admin-cert.sh DIR list
#   admin-cert.sh DIR revoke FINGERPRINT       (the first 12 characters are enough)
#
# After issue or revoke, copy DIR/allowed.txt to the server. It takes effect at once.
set -eu
umask 077
usage() { sed -n '5,8p' "$0" | sed 's/^# *//'; exit 2; }
[ $# -ge 2 ] || usage
DIR=$1; CMD=$2; shift 2
die() { echo "$*" >&2; exit 1; }
ready() { [ -f "$DIR/ca.key" ] || die "No certificate authority in $DIR yet. Run: $0 $DIR init"; }

case "$CMD" in
init)
  [ ! -e "$DIR/ca.key" ] || die "$DIR already has one. Making another would stop every certificate working."
  mkdir -p "$DIR"; chmod 700 "$DIR"
  printf '[req]\ndistinguished_name=dn\nprompt=no\nx509_extensions=v3\n[dn]\nCN=Queue administrators %s\n[v3]\nbasicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n' "$(openssl rand -hex 4)" > "$DIR/ca.cnf"
  openssl ecparam -name prime256v1 -genkey -noout -out "$DIR/ca.key"
  openssl req -x509 -new -sha256 -days 3650 -key "$DIR/ca.key" -config "$DIR/ca.cnf" -out "$DIR/ca.crt"
  : > "$DIR/allowed.txt"; chmod 644 "$DIR/ca.crt" "$DIR/allowed.txt"
  echo "Made $DIR/ca.crt. Keep $DIR/ca.key private and backed up."
  ;;
issue)
  [ $# -eq 2 ] || usage
  ready; USER_NAME=$1; DEVICE=$2
  case "$USER_NAME$DEVICE" in *[!A-Za-z0-9._@-]*) die "Use only letters, digits and . _ @ - in the username and device name";; esac
  OUT="$DIR/$USER_NAME-$DEVICE"
  [ ! -e "$OUT.p12" ] || die "$OUT.p12 already exists"
  T=$(mktemp -d); trap 'rm -rf "$T"' EXIT INT TERM
  printf '[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=%s (%s)\n[v3]\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n' "$USER_NAME" "$DEVICE" > "$T/c.cnf"
  openssl ecparam -name prime256v1 -genkey -noout -out "$T/c.key"
  openssl req -new -sha256 -key "$T/c.key" -config "$T/c.cnf" -out "$T/c.csr"
  openssl x509 -req -sha256 -days 730 -in "$T/c.csr" -CA "$DIR/ca.crt" -CAkey "$DIR/ca.key" -set_serial "0x$(openssl rand -hex 16)" \
    -extfile "$T/c.cnf" -extensions v3 -out "$T/c.crt" 2>/dev/null
  echo "Choose a password for the certificate file. You type it once on the device when installing it."
  # These older settings are the ones every phone and computer can open; the file is only for moving it to the device.
  openssl pkcs12 -export -inkey "$T/c.key" -in "$T/c.crt" -certfile "$DIR/ca.crt" -name "$USER_NAME ($DEVICE)" \
    -keypbe PBE-SHA1-3DES -certpbe PBE-SHA1-3DES -macalg sha1 ${P12_PASS_FILE:+-passout "file:$P12_PASS_FILE"} -out "$T/c.p12"
  FP=$(openssl x509 -in "$T/c.crt" -outform DER | openssl dgst -sha256 | sed 's/.*= *//')
  [ ${#FP} -eq 64 ] || die "Could not read the certificate's fingerprint"
  mv "$T/c.p12" "$OUT.p12"
  echo "$FP $USER_NAME $DEVICE $(date +%Y-%m-%d)" >> "$DIR/allowed.txt"
  echo "Made $OUT.p12 (works for two years). Now copy $DIR/allowed.txt to the server and install the .p12 on the device."
  ;;
list) ready; [ -s "$DIR/allowed.txt" ] && cut -c1-12,65- "$DIR/allowed.txt" || echo "None issued." ;;
revoke)
  [ $# -eq 1 ] || usage
  ready
  case "$1" in *[!0-9a-f]*|"") die "Give the fingerprint shown by: $0 $DIR list";; esac
  [ ${#1} -ge 12 ] || die "Give at least 12 characters of the fingerprint"
  grep -q "^$1" "$DIR/allowed.txt" || die "Not found"
  grep -v "^$1" "$DIR/allowed.txt" > "$DIR/allowed.new" || true
  chmod 644 "$DIR/allowed.new"; mv "$DIR/allowed.new" "$DIR/allowed.txt"
  echo "Removed. Now copy $DIR/allowed.txt to the server."
  ;;
*) usage ;;
esac
