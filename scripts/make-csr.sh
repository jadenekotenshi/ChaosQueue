#!/bin/sh
# Create a private key and a certificate signing request (CSR) for the ChaosQueue web front end.
# The private key is created here, on this machine, and never leaves it; only the .csr goes to the CA.
#
#   scripts/make-csr.sh chaosqueue.angel.xebec.ws [more-hostnames-or-IPs ...]
#
# Every name or IP people will type in the browser must be listed (they become Subject Alternative Names).
set -eu
HOST=${1:?usage: make-csr.sh HOSTNAME [extra-hostname-or-IP ...]}
shift
umask 077
DIR=$(cd "$(dirname "$0")/.." && pwd)/certs
mkdir -p "$DIR"
KEY="$DIR/$HOST.key"; CSR="$DIR/$HOST.csr"
if [ -e "$KEY" ]; then echo "Refusing to overwrite existing key: $KEY" >&2; exit 1; fi
SAN="DNS:$HOST"
for n in "$@"; do
  case "$n" in
    *[!0-9.]*) SAN="$SAN,DNS:$n" ;;   # contains a non-digit/dot -> hostname
    *)         SAN="$SAN,IP:$n" ;;
  esac
done
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
  -keyout "$KEY" -out "$CSR" -subj "/CN=$HOST" \
  -addext "subjectAltName=$SAN" \
  -addext "keyUsage=critical,digitalSignature" \
  -addext "extendedKeyUsage=serverAuth"
chmod 600 "$KEY"
echo "Key (keep private): $KEY"
echo "CSR (send to the CA): $CSR"
openssl req -in "$CSR" -noout -verify -subject 2>&1
openssl req -in "$CSR" -noout -text | grep -A1 -E "Subject Alternative Name|Key Usage|Extended Key Usage|Public Key Algorithm|ASN1 OID"
