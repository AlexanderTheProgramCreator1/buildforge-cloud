# BuildForge Cloud (prototype)

A private, authenticated cloud build API for the BuildForge project.

## Included toolchains

- Python: packages a project containing root-level __main__.py into a .pyz
- C++: compiles .cpp, .cc, or .cxx source with g++
- Go: compiles a .go source file
- Rust: compiles a .rs source file with rustc
- Java: compiles a .java source file and packages class files into a JAR
- C#: compiles a .cs source file with Mono mcs

The existing BuildForge local worker remains separate.

## Deploy on Railway

1. Create a Railway project from this private GitHub repository.
2. Railway should detect the root Dockerfile.
3. Add a service variable named BUILDFORGE_API_KEY with a long random secret value. Keep it private.
4. Deploy the service and generate a public domain.
5. Visit https://YOUR-DOMAIN/health. It should return a small JSON health response.

The key is required for every endpoint except /health.

## API

- GET /health — public health check
- GET /v1/toolchains — compiler availability (Bearer token required)
- POST /v1/build — multipart upload with file (ZIP), language, and optional entrypoint
- GET /v1/artifacts/{build_id} — retrieve a build artifact (Bearer token required)

Send Authorization: Bearer YOUR_BUILDFORGE_API_KEY.

Limits: 10 MiB upload, 50 MiB expanded archive, 90-second compiler timeout.

## Important security notice

This is a single-user development prototype, not a hardened multi-tenant build platform. Compilers process untrusted input and may contain vulnerabilities. Build jobs run inside the service container; this prototype does not provide a separate OS-level sandbox per build, strong CPU/memory isolation, artifact expiry, or multi-user quotas. Keep the Railway service private to your own use, do not distribute its API key, and do not expose it as a public build endpoint. Do not upload confidential source code unless you are comfortable with the hosting provider processing it.

Before public or multi-user use, move each build into a disposable isolated worker or VM with strict resource limits, no access to service secrets or internal network, cleanup, quotas, and short-lived artifact storage.

## Current status

This cloud API is separate from the BuildForge ChatGPT plugin package. Deploying this repository does not automatically connect the plugin; its remote MCP integration must be updated and verified as a separate step.
