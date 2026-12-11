from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import re
import runpy
import subprocess

import pyarrow.parquet as pq
import requests


root = Path(__file__).resolve().parent.parent
project = root.parent.parent
eval_dir = project / "evaluation"
config = json.loads((eval_dir / "config.json").read_text())
split = json.loads((eval_dir / "split.json").read_text())
pin = config["upstream"]["datasetRevision"]
source = "https://hf-mirror.com/datasets/Tevatron/browsecomp-plus"
git = ["git", "-C", str(root / "provenance/dataset-git")]
expected = set(split["dev"] + split["formal"])
decrypt = runpy.run_path(str(root / "upstream/scripts_build_index/decrypt_dataset.py"))


class RangeFile(io.RawIOBase):
    def __init__(self, url, size, digest):
        self.url = url
        self.size = size
        self.digest = digest
        self.session = requests.Session()
        self.session.trust_env = False
        self.pos = 0
        self.fetched = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        self.pos = [0, self.pos, self.size][whence] + offset
        return self.pos

    def tell(self):
        return self.pos

    def read(self, count=-1):
        start = self.pos
        stop = min(start + count, self.size) if count >= 0 else self.size
        if stop <= start:
            return b""
        if stop - start > 16 * 1024 * 1024 or self.fetched + stop - start > 48 * 1024 * 1024:
            raise ValueError("Projected column reads exceeded range budget")
        for attempt in range(3):
            try:
                with self.session.get(self.url, headers={"Range": f"bytes={start}-{stop - 1}"},
                                      timeout=(10, 18), stream=True) as response:
                    response.raise_for_status()
                    provenance = response.history[0].headers if response.history else response.headers
                    if provenance.get("x-repo-commit") != pin or provenance.get("x-linked-etag", "").strip('"') != self.digest:
                        raise ValueError("Unexpected source revision or LFS object")
                    if response.status_code != 206 or response.headers.get("content-range") != f"bytes {start}-{stop - 1}/{self.size}":
                        raise ValueError("Parquet data host did not serve requested byte range")
                    data = response.content
                    if len(data) != stop - start:
                        raise ValueError("Partial parquet block")
                    self.fetched += len(data)
                    self.pos = stop
                    return data
            except requests.RequestException:
                if attempt == 2:
                    # Avoid logging a resolved signed URL carried by the exception.
                    raise RuntimeError("Public Parquet range request failed three times") from None

    def close(self):
        self.session.close()
        super().close()


def read_shard(filename):
    source_path = f"data/{filename}"
    pointer = subprocess.check_output(git + ["show", f"{pin}:{source_path}"], text=True)
    digest, size = re.fullmatch(r"version https://git-lfs.github.com/spec/v1\noid sha256:([a-f0-9]{64})\nsize (\d+)\n", pointer).groups()
    with RangeFile(f"{source}/resolve/{pin}/{source_path}", int(size), digest) as file:
        parquet = pq.ParquetFile(file, pre_buffer=False)
        rows = parquet.read(columns=["query_id", "query", "answer"], use_threads=False).to_pylist()
        print(f"{filename}: inspected {len(rows)} rows with {file.fetched} bytes", flush=True)
    return [decrypt["transform_decrypt"](row, decrypt["DEFAULT_CANARY"], {"query_id"})
            for row in rows if row["query_id"] in expected]


def main():
    actual = subprocess.check_output(git + ["rev-parse", "FETCH_HEAD"], text=True).strip()
    if actual != pin:
        raise ValueError("Unexpected dataset metadata revision")
    names = subprocess.check_output(git + ["ls-tree", "--name-only", f"{pin}:data"], text=True).splitlines()
    if len(names) != 6 or any(not re.fullmatch(r"test-[0-9]{5}-of-00006\.parquet", name) for name in names):
        raise ValueError("Unexpected pinned dataset shards")
    with ThreadPoolExecutor(max_workers=3) as pool:
        by_id = {row["query_id"]: row for block in pool.map(read_shard, names) for row in block}
    if set(by_id) != expected or not all(set(row) == {"query_id", "query", "answer"} and row["query"] and row["answer"] for row in by_id.values()):
        raise ValueError("Selected question payload does not match the frozen split")
    with (root / "scoring/answers.jsonl").open("x", encoding="utf-8") as output:
        for question_id in split["dev"] + split["formal"]:
            output.write(json.dumps(by_id[question_id], ensure_ascii=False) + "\n")
    print(f"Verified {len(by_id)} selected IDs and stored offline scorer inputs")


if __name__ == "__main__":
    main()
