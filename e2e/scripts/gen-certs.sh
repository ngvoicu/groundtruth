#!/usr/bin/env bash
set -euo pipefail

OUT_DIR="${1:?usage: gen-certs.sh <out-dir>}"
mkdir -p "$OUT_DIR"
chmod 0700 "$OUT_DIR"

cat >"$OUT_DIR/ca.cnf" <<'EOF'
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no

[dn]
CN = Pi Stack E2E Ephemeral Root CA

[v3_ca]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always,issuer
EOF

cat >"$OUT_DIR/leaf.cnf" <<'EOF'
[req]
distinguished_name = dn
req_extensions = v3_req
prompt = no

[dn]
CN = api.anthropic.com

[v3_req]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = @alt_names

[alt_names]
DNS.1 = api.anthropic.com
DNS.2 = platform.claude.com
DNS.3 = chatgpt.com
DNS.4 = auth.openai.com
DNS.5 = api.openai.com
DNS.6 = generativelanguage.googleapis.com
DNS.7 = openrouter.ai
DNS.8 = ai-gateway.vercel.sh
DNS.9 = providers.dev
DNS.10 = pi.dev
DNS.11 = localhost
IP.1 = 127.0.0.1
EOF

openssl ecparam -name prime256v1 -genkey -noout -out "$OUT_DIR/ca.key"
openssl req -x509 -new -key "$OUT_DIR/ca.key" -sha256 -days 2 \
	-config "$OUT_DIR/ca.cnf" -out "$OUT_DIR/ca.pem"

openssl ecparam -name prime256v1 -genkey -noout -out "$OUT_DIR/leaf.key"
openssl req -new -key "$OUT_DIR/leaf.key" -config "$OUT_DIR/leaf.cnf" -out "$OUT_DIR/leaf.csr"
openssl x509 -req -in "$OUT_DIR/leaf.csr" -CA "$OUT_DIR/ca.pem" -CAkey "$OUT_DIR/ca.key" \
	-CAcreateserial -sha256 -days 2 -extensions v3_req -extfile "$OUT_DIR/leaf.cnf" \
	-out "$OUT_DIR/leaf.pem" 2>/dev/null

openssl verify -CAfile "$OUT_DIR/ca.pem" "$OUT_DIR/leaf.pem" >/dev/null

# Remove CA private key and intermediate CSR/config files before mounting :ro.
rm -f \
	"${OUT_DIR:?}/ca.key" \
	"${OUT_DIR:?}/ca.cnf" \
	"${OUT_DIR:?}/ca.srl" \
	"${OUT_DIR:?}/leaf.cnf" \
	"${OUT_DIR:?}/leaf.csr"

chmod 0644 "$OUT_DIR/ca.pem" "$OUT_DIR/leaf.pem"
chmod 0600 "$OUT_DIR/leaf.key"
