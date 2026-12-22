FROM node:26-slim

ARG PI_VERSION=1.11.0

ENV PI_STACK_E2E_CONTAINER=1 \
	PI_VERSION=${PI_VERSION} \
	NODE_ENV=test

RUN printf 'pi-stack-e2e\n' > /etc/pi-stack-e2e-container

WORKDIR /app

COPY package.json tsconfig.json biome.json ./

RUN node -e '\
	const fs = require("node:fs"); \
	const pkg = JSON.parse(fs.readFileSync("package.json", "utf8")); \
	const piVersion = process.env.PI_VERSION; \
	if (!piVersion) throw new Error("PI_VERSION build arg must be non-empty"); \
	pkg.dependencies["@earendil-works/pi-coding-agent"] = piVersion; \
	pkg.dependencies["@earendil-works/pi-ai"] = piVersion; \
	fs.writeFileSync("package.json", JSON.stringify(pkg, null, "\t") + "\n"); \
' && npm install --no-audit --no-fund && npm cache clean --force

COPY src ./src
COPY tests ./tests

CMD ["node", "--test", "--test-concurrency=1", "tests/*.test.ts"]
