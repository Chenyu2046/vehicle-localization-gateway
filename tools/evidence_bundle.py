#!/usr/bin/env python3
"""Archive and restore raw qualification files as checked, size-bounded gzip-tar parts."""
import argparse
import contextlib
import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import tarfile
import tempfile

CHUNK = 256 * 1024


def safe_name(name):
    if not isinstance(name, str) or not name or ":" in name or "\\" in name or "\x00" in name:
        raise ValueError("invalid member name")
    p = PurePosixPath(name)
    if p.is_absolute() or name != p.as_posix() or any(x in (".", "..") for x in p.parts) or not p.parts:
        raise ValueError("non-canonical member name")
    return name


class HashedReader:
    def __init__(self, stream):
        self.stream, self.sha, self.count = stream, hashlib.sha256(), 0

    def read(self, n):
        data = self.stream.read(n)
        self.sha.update(data)
        self.count += len(data)
        return data


class PartWriter:
    def __init__(self, root, prefix, limit):
        self.root,self.prefix,self.limit = root,prefix,limit
        self.file,self.size,self.parts = None,0,[]

    def close_part(self):
        if self.file:
            self.file.close()
            self.parts.append({"name":self.name, "bytes":self.size, "sha256":self.sha.hexdigest()})
            self.file = None

    def write(self, data):
        pos = 0
        view = memoryview(data)
        while pos < len(view):
            if self.file is None:
                self.name = f"{self.prefix}.tar.gz.part-{len(self.parts)+1:03d}"
                self.file = (self.root/self.name).open("xb")
                self.sha,self.size = hashlib.sha256(),0
            n = min(len(view)-pos,self.limit-self.size)
            part = view[pos:pos+n]
            self.file.write(part); self.sha.update(part); self.size += n; pos += n
            if self.size == self.limit:
                self.close_part()
        return pos

    def flush(self):
        if self.file:
            self.file.flush()


def fresh_path(dest):
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f"refusing to overwrite: {dest}")
    dest.parent.mkdir(parents=True,exist_ok=True)


def pack(source, dest, prefix, limit=12*1024*1024):
    source,dest=source.resolve(),dest.absolute()
    if not source.is_dir() or source==dest or source in dest.parents:
        raise ValueError("use separate input/output directories")
    if limit<512 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,75}",prefix):
        raise ValueError("invalid part size/prefix")
    fresh_path(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        staging=Path(tmp)/"ready";staging.mkdir()
        parts=PartWriter(staging,prefix,limit); records=[]
        try:
            with gzip.GzipFile(fileobj=parts,mode="wb",compresslevel=5,mtime=0) as z:
                with tarfile.open(fileobj=z,mode="w|",format=tarfile.PAX_FORMAT) as archive:
                    for path in sorted(source.rglob("*")):
                        if path.is_symlink():raise ValueError("symlink is not raw evidence")
                        if path.is_dir():continue
                        if not path.is_file():raise ValueError("non-file evidence")
                        name=safe_name(path.relative_to(source).as_posix())
                        info=tarfile.TarInfo(name);info.size=path.stat().st_size
                        info.mode=0o644;info.mtime=0
                        with path.open("rb") as f:
                            reader=HashedReader(f);archive.addfile(info,reader)
                            if reader.count!=info.size or f.read(1):raise ValueError("input changed during pack: "+name)
                        records.append({"path":name,"bytes":info.size,"sha256":reader.sha.hexdigest()})
        finally:
            parts.close_part()
        if not records:raise ValueError("no evidence files")
        index={"schema":1,"format":"tar.gz split by bytes; concatenate in listed order",
               "files":records,"parts":parts.parts}
        (staging/(prefix+".index.json")).write_text(json.dumps(index,sort_keys=True,indent=2)+"\n")
        staging.rename(dest)
    return index


class PartReader:
    def __init__(self, root, parts):
        self.root,self.parts,self.i,self.file,self.size=root,parts,0,None,0

    def read(self, n):
        data=bytearray()
        while len(data)<n and self.i<len(self.parts):
            p=self.parts[self.i]
            if self.file is None:
                self.file=(self.root/p["name"]).open("rb")
                self.sha,self.size=hashlib.sha256(),0
            buf=self.file.read(min(n-len(data),CHUNK))
            if buf:
                data.extend(buf);self.sha.update(buf);self.size+=len(buf)
                if self.size>p["bytes"]:raise ValueError("part too long: "+p["name"])
            else:
                self.file.close();self.file=None;self.i+=1
                if self.size!=p["bytes"] or self.sha.hexdigest()!=p["sha256"]:
                    raise ValueError("part hash/size: "+p["name"])
        return bytes(data)

    def close(self):
        if self.file:self.file.close()


def _records(index):
    if index.get("schema")!=1 or not index.get("parts") or not index.get("files"):
        raise ValueError("invalid evidence index")
    for group, key in (("parts","name"),("files","path")):
        seen=set()
        for record in index[group]:
            name=safe_name(record[key])
            if (group=="parts" and "/" in name) or name in seen:raise ValueError("duplicate or non-local name: "+name)
            if type(record.get("bytes")) is not int or record["bytes"]<0 or not re.fullmatch(r"[0-9a-f]{64}",record.get("sha256","")):
                raise ValueError("invalid size or checksum: "+name)
            seen.add(name)


def verify(index_path, dest=None, compare_source=None):
    index=json.loads(index_path.read_text());_records(index)
    records={r["path"]:r for r in index["files"]}; seen=set()
    if dest is not None:fresh_path(dest)
    if compare_source is not None:
        actual={p.relative_to(compare_source).as_posix() for p in compare_source.rglob("*") if p.is_file()}
        if actual!=set(records):raise ValueError("source file-set differs from index")
    with contextlib.ExitStack() as stack:
        if dest is not None:
            parent=Path(stack.enter_context(tempfile.TemporaryDirectory(dir=dest.parent)))
            stage=parent/"work";stage.mkdir()
        inp=PartReader(index_path.parent,index["parts"]);stack.callback(inp.close)
        with gzip.GzipFile(fileobj=inp,mode="rb") as z:
            with tarfile.open(fileobj=z,mode="r|") as archive:
                for item in archive:
                    name=safe_name(item.name);r=records.get(name)
                    if r is None or name in seen or not item.isreg() or item.size!=r["bytes"]:
                        raise ValueError("unexpected file/size in archive: "+name)
                    seen.add(name)
                    with contextlib.ExitStack() as streams:
                        data=streams.enter_context(archive.extractfile(item))
                        out=None;orig=None
                        if dest is not None:
                            target=stage/name;target.parent.mkdir(parents=True,exist_ok=True)
                            out=streams.enter_context(target.open("xb"))
                        if compare_source is not None:orig=streams.enter_context((compare_source/name).open("rb"))
                        h=hashlib.sha256()
                        while True:
                            buf=data.read(CHUNK)
                            if not buf:break
                            h.update(buf)
                            if out:out.write(buf)
                            if orig and orig.read(len(buf))!=buf:raise ValueError("source differs: "+name)
                        if h.hexdigest()!=r["sha256"] or (orig and orig.read(1)):
                            raise ValueError("file checksum mismatch: "+name)
            while z.read(CHUNK):pass  # verify the stream footer, not just the last tar entry
        while inp.read(CHUNK):pass
        if seen != set(records):raise ValueError("missing file in archive")
        if dest is not None:stage.rename(dest)
    return len(seen)


def main():
    ap=argparse.ArgumentParser(description=__doc__);command=ap.add_subparsers(dest="cmd",required=True)
    p=command.add_parser("pack");p.add_argument("source",type=Path);p.add_argument("dest",type=Path)
    p.add_argument("--prefix",required=True);p.add_argument("--part-mib",type=int,default=12,choices=range(1,65),metavar="1..64")
    v=command.add_parser("verify");v.add_argument("index",type=Path);v.add_argument("--compare-source",type=Path)
    r=command.add_parser("restore");r.add_argument("index",type=Path);r.add_argument("dest",type=Path)
    a=ap.parse_args()
    if a.cmd=="pack":
        i=pack(a.source,a.dest,a.prefix,a.part_mib*1024*1024)
        print(f"packed {len(i['files'])} files into {len(i['parts'])} parts")
    else:
        n=verify(a.index,getattr(a,"dest",None),getattr(a,"compare_source",None))
        print(f"verified {n} files")
if __name__=="__main__":main()
