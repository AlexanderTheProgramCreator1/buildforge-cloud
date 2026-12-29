import os
import re
import shutil
import subprocess
import tempfile
import secrets
import zipfile
from pathlib import Path, PurePosixPath

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse

ARTIFACT_ROOT = Path(os.environ.get("BUILDFORGE_ARTIFACT_DIR", "/tmp/buildforge-artifacts"))
ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
API_KEY = os.environ.get("BUILDFORGE_API_KEY", "")
MAX_UPLOAD = 10 * 1024 * 1024
MAX_EXTRACTED = 50 * 1024 * 1024
BUILD_TIMEOUT = 90
MAX_LOG = 12000

app = FastAPI(title="BuildForge Cloud", version="0.1.0")


def authorize(authorization: str | None):
    if not API_KEY:
        raise HTTPException(503, "Server is not configured: set BUILDFORGE_API_KEY.")
    if not authorization or not secrets.compare_digest(authorization, "Bearer " + API_KEY):
        raise HTTPException(401, "Invalid or missing bearer token.")


def safe_extract(archive: Path, destination: Path):
    total = 0
    try:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                rel = PurePosixPath(info.filename.replace("\\", "/"))
                mode = info.external_attr >> 16
                if rel.is_absolute() or ".." in rel.parts or not rel.parts:
                    raise HTTPException(400, "Archive contains an unsafe path.")
                if (mode & 0o170000) == 0o120000:
                    raise HTTPException(400, "Symbolic links are not allowed.")
                total += info.file_size
                if total > MAX_EXTRACTED:
                    raise HTTPException(413, "Expanded archive exceeds 50 MiB.")
                target = destination.joinpath(*rel.parts)
                target.resolve().relative_to(destination.resolve())
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile:
        raise HTTPException(400, "Upload must be a valid ZIP archive.")


def run_build(command: list[str], cwd: Path):
    temp_dir = cwd / ".tmp"
    temp_dir.mkdir(exist_ok=True)
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": str(cwd),
        "TMPDIR": str(temp_dir),
        "LANG": "C.UTF-8",
        "GO111MODULE": "off",
    }
    try:
        proc = subprocess.run(
            command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=BUILD_TIMEOUT, check=False
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(408, "Build timed out.")
    return proc.returncode, (proc.stdout or "")[-MAX_LOG:]


@app.get("/health")
def health():
    return {"status": "ok", "service": "BuildForge Cloud", "version": "0.1.0"}


@app.get("/v1/toolchains")
def toolchains(authorization: str | None = Header(default=None)):
    authorize(authorization)
    checks = {
        "python": ["python3", "--version"],
        "cpp": ["g++", "--version"],
        "go": ["go", "version"],
        "rust": ["rustc", "--version"],
        "java": ["javac", "-version"],
        "csharp": ["mcs", "--version"],
    }
    found = {}
    for name, cmd in checks.items():
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=5)
            found[name] = {"available": p.returncode == 0, "version": (p.stdout or "").strip()[:300]}
        except (OSError, subprocess.TimeoutExpired):
            found[name] = {"available": False, "version": ""}
    return {"toolchains": found}


@app.post("/v1/build")
async def build(
    file: UploadFile = File(...),
    language: str = Form(...),
    entrypoint: str = Form(""),
    authorization: str | None = Header(default=None),
):
    authorize(authorization)
    language = language.lower().strip()
    if language not in {"python", "cpp", "go", "rust", "java", "csharp"}:
        raise HTTPException(400, "Supported languages: python, cpp, go, rust, java, csharp.")
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "ZIP upload exceeds 10 MiB.")
    if not data:
        raise HTTPException(400, "The uploaded ZIP is empty.")

    build_id = secrets.token_urlsafe(18)
    with tempfile.TemporaryDirectory(prefix="buildforge-") as temp:
        root = Path(temp)
        archive = root / "project.zip"
        archive.write_bytes(data)
        source = root / "source"
        source.mkdir()
        safe_extract(archive, source)

        relative = entrypoint.replace("\\", "/").strip()
        target = None
        if relative:
            rel = PurePosixPath(relative)
            if rel.is_absolute() or ".." in rel.parts:
                raise HTTPException(400, "Entrypoint must be a relative project path.")
            target = source.joinpath(*rel.parts)
            if not target.resolve().is_relative_to(source.resolve()) or not target.is_file():
                raise HTTPException(400, "Entrypoint was not found inside the uploaded project.")

        output = root / "output"
        output.mkdir()
        command = None

        if language == "python":
            if not (source / "__main__.py").is_file():
                raise HTTPException(400, "Python ZIP builds require __main__.py at the project root.")
            artifact = output / "application.pyz"
            command = ["python3", "-m", "zipapp", str(source), "-o", str(artifact), "-p", "/usr/bin/env python3"]
        elif language == "cpp":
            target = target or next(iter(sorted(source.rglob("*.cpp"))), None)
            if not target or target.suffix.lower() not in {".cpp", ".cc", ".cxx"}:
                raise HTTPException(400, "Provide a C++ entrypoint ending in .cpp, .cc, or .cxx.")
            artifact = output / "application"
            command = ["g++", "-std=c++17", "-O2", str(target), "-o", str(artifact)]
        elif language == "go":
            target = target or (source / "main.go")
            if not target.is_file() or target.suffix != ".go":
                raise HTTPException(400, "Provide a Go entrypoint ending in .go.")
            artifact = output / "application"
            command = ["go", "build", "-o", str(artifact), str(target)]
        elif language == "rust":
            target = target or (source / "main.rs")
            if not target.is_file() or target.suffix != ".rs":
                raise HTTPException(400, "Provide a Rust entrypoint ending in .rs.")
            artifact = output / "application"
            command = ["rustc", "--edition=2021", "-O", str(target), "-o", str(artifact)]
        elif language == "java":
            target = target or next(iter(sorted(source.rglob("*.java"))), None)
            if not target or target.suffix != ".java":
                raise HTTPException(400, "Provide a Java entrypoint ending in .java.")
            classes = output / "classes"
            classes.mkdir()
            code, log = run_build(["javac", "-d", str(classes), str(target)], source)
            if code != 0:
                raise HTTPException(422, "Compilation failed.\n" + log)
            artifact = output / "application.jar"
            code, log = run_build(["jar", "--create", "--file", str(artifact), "-C", str(classes), "."], source)
            if code != 0:
                raise HTTPException(422, "Packaging failed.\n" + log)
        elif language == "csharp":
            target = target or next(iter(sorted(source.rglob("*.cs"))), None)
            if not target or target.suffix != ".cs":
                raise HTTPException(400, "Provide a C# entrypoint ending in .cs.")
            artifact = output / "application.exe"
            command = ["mcs", "-optimize+", "-out:" + str(artifact), str(target)]

        if command:
            code, log = run_build(command, source)
            if code != 0:
                raise HTTPException(422, "Compilation failed.\n" + log)
        if not artifact.is_file():
            raise HTTPException(500, "Compiler completed but no artifact was produced.")

        final_path = ARTIFACT_ROOT / (build_id + (artifact.suffix or ".bin"))
        shutil.copy2(artifact, final_path)
        return {
            "build_id": build_id,
            "language": language,
            "artifact_name": artifact.name,
            "artifact_size": final_path.stat().st_size,
            "download_path": "/v1/artifacts/" + build_id,
            "log": "Build completed successfully."
        }


@app.get("/v1/artifacts/{artifact_id}")
def get_artifact(artifact_id: str, authorization: str | None = Header(default=None)):
    authorize(authorization)
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", artifact_id):
        raise HTTPException(400, "Invalid artifact ID.")
    matches = list(ARTIFACT_ROOT.glob(artifact_id + ".*"))
    if not matches:
        raise HTTPException(404, "Artifact not found or expired.")
    path = matches[0]
    return FileResponse(path, filename="buildforge-" + path.name.split(".", 1)[-1])
