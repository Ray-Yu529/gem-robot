"""Hash a candidate directory.

Per-file hash: sha256 of the raw bytes.
Directory hash: sha256 of the text made of one line per file, sorted by posix relative path:
    "<relative path>\\t<file sha256>\\n"
Usage:
    python harness_audit/tools/hash_candidates.py <dir>            print manifest and directory hash
    python harness_audit/tools/hash_candidates.py <dir> --check <manifest>   exit 1 if it differs
"""
import hashlib
import pathlib
import sys


def file_hashes(root):
    root = pathlib.Path(root)
    rows = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rows.append((path.relative_to(root).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()))
    return sorted(rows)


def manifest_text(root):
    return "".join("%s\t%s\n" % row for row in file_hashes(root))


def directory_hash(root):
    return hashlib.sha256(manifest_text(root).encode("utf-8")).hexdigest()


def main(argv):
    root = argv[1]
    text = manifest_text(root)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if len(argv) >= 4 and argv[2] == "--check":
        expected = pathlib.Path(argv[3]).read_text(encoding="utf-8").replace("\r\n", "\n")
        want = expected.split("DIRECTORY_SHA256 ")[-1].strip()
        body = expected.split("DIRECTORY_SHA256 ")[0]
        if body != text or want != digest:
            print("MISMATCH: directory hash %s, manifest says %s" % (digest, want))
            return 1
        print("ok", digest)
        return 0
    sys.stdout.write(text)
    print("DIRECTORY_SHA256 " + digest)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
