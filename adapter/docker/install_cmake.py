"""Install a pinned CMake from its PyPI wheel into a prefix (no pip needed).

Used by adapter/Dockerfile: the build base (buildpack-deps:bookworm) has
compilers but neither cmake nor pip. The wheel is fetched from PyPI's file
host, checked against a pinned sha256 and unpacked.
    python3 install_cmake.py [prefix]          (default /usr/local)
HTTPS_PROXY is honoured by urllib. An extra CA bundle for a TLS-inspecting
proxy can be given via the EXTRA_CA_FILE environment variable.
"""
import hashlib
import os
import platform
import ssl
import sys
import tempfile
import urllib.request
import zipfile

VERSION = "3.31.6"
BASE = "https://files.pythonhosted.org/packages/"
WHEELS = {
    "x86_64": (
        "59/e8/096984b89133681533650b9078c5ed1c5c9b534e869b5487f22d4de1935c/"
        "cmake-3.31.6-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        "1c8b05df0602365da91ee6a3336fe57525b137706c4ab5675498f662ae1dbcec",
    ),
    "aarch64": (
        "1e/97/c950850b00daf4a79c38a9f2e463dc75581a43a9575186439cff43cf4740/"
        "cmake-3.31.6-py3-none-manylinux_2_17_aarch64.manylinux2014_aarch64.whl",
        "42d9883b8958da285d53d5f69d40d9650c2d1bcf922d82b3ebdceb2b3a7d4521",
    ),
}


def main() -> int:
    prefix = sys.argv[1] if len(sys.argv) > 1 else "/usr/local"
    arch = platform.machine()
    if arch not in WHEELS:
        print(f"install_cmake: unsupported architecture {arch}", file=sys.stderr)
        return 1
    path, sha256 = WHEELS[arch]
    ctx = ssl.create_default_context()
    extra_ca = os.environ.get("EXTRA_CA_FILE")
    if extra_ca and os.path.isfile(extra_ca):
        ctx.load_verify_locations(cafile=extra_ca)
    with urllib.request.urlopen(BASE + path, context=ctx, timeout=120) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        print("install_cmake: sha256 mismatch", file=sys.stderr)
        return 1
    with tempfile.TemporaryFile() as f:
        f.write(data)
        with zipfile.ZipFile(f) as z:
            root = "cmake/data/"
            for info in z.infolist():
                if not info.filename.startswith(root) or info.is_dir():
                    continue
                dest = os.path.join(prefix, info.filename[len(root):])
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(info) as src, open(dest, "wb") as out:
                    out.write(src.read())
                mode = (info.external_attr >> 16) & 0o777
                os.chmod(dest, mode or 0o644)
    print(f"install_cmake: cmake {VERSION} ({arch}) installed under {prefix}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
