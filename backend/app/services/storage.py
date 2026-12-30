"""存储抽象（docs/12 §2.4）：业务代码只依赖 StorageBackend 协议。

实现：LocalStorage（开发/单测）、S3Storage（MinIO/生产）。未来迁云零改动。
"""

from pathlib import Path
from typing import BinaryIO, Protocol, runtime_checkable
from urllib.parse import urlsplit

from minio import Minio


@runtime_checkable
class StorageBackend(Protocol):
    def put(self, key: str, data: BinaryIO, length: int = -1, content_type: str = "") -> str: ...
    def get(self, key: str) -> bytes: ...
    def exists(self, key: str) -> bool: ...
    def presign_download(self, key: str) -> str: ...
    def healthcheck(self) -> bool: ...
    def delete(self, key: str) -> None: ...
    def delete_prefix(self, prefix: str) -> None: ...


class LocalStorage:
    def __init__(self, root: str) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # 防路径穿越（docs/19 §7）：key 不允许含 ..
        if ".." in Path(key).parts:
            raise ValueError(f"非法存储 key: {key}")
        return self._root / key

    def put(self, key: str, data: BinaryIO, length: int = -1, content_type: str = "") -> str:
        # content_type 仅对象存储有意义（预览 iframe 依赖 MIME，docs/10 §4）；本地模式忽略
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as destination:
            import shutil

            shutil.copyfileobj(data, destination, length=1024 * 1024)
        return str(path)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def presign_download(self, key: str) -> str:
        # 本地模式无预签名概念，返回文件路径（仅开发用）
        return str(self._path(key))

    def healthcheck(self) -> bool:
        return self._root.exists()

    def delete(self, key: str) -> None:
        path = self._path(key)
        if path.exists():
            path.unlink()

    def delete_prefix(self, prefix: str) -> None:
        root = self._path(prefix)
        if not root.exists():
            return
        for child in sorted(root.rglob("*"), reverse=True):
            if child.is_file():
                child.unlink()
        for child in sorted(root.rglob("*"), reverse=True):
            if child.is_dir():
                child.rmdir()
        if root.is_dir():
            root.rmdir()


def _presign_client(public_endpoint: str, access_key: str, secret_key: str) -> Minio:
    """独立预签名客户端（docs/12 §2.4）：host 计入 SigV4 签名，事后改写 URL 会 403，
    故须按浏览器可达端点签名。预签名为纯本地计算；显式 region 跳过服务端探测
    （容器内访问不到公开端点）。"""
    pub = urlsplit(public_endpoint.rstrip("/"))
    return Minio(
        pub.netloc,
        access_key=access_key,
        secret_key=secret_key,
        secure=pub.scheme == "https",
        region="us-east-1",
    )


class S3Storage:
    def __init__(
        self,
        endpoint: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        secure: bool = False,
        public_endpoint: str = "",
    ) -> None:
        host = endpoint.removeprefix("http://").removeprefix("https://")
        self._client = Minio(host, access_key=access_key, secret_key=secret_key, secure=secure)
        self._bucket = bucket
        # 预签名走浏览器可达端点（docs/12 §2.4）；空则用内部端点（仅服务端间调用场景）
        self._signer = (
            _presign_client(public_endpoint, access_key, secret_key)
            if public_endpoint
            else self._client
        )
        if not self._client.bucket_exists(bucket):
            self._client.make_bucket(bucket)

    def put(self, key: str, data: BinaryIO, length: int = -1, content_type: str = "") -> str:
        self._client.put_object(
            self._bucket,
            key,
            data,
            length,
            content_type=content_type or "application/octet-stream",
        )
        return f"s3://{self._bucket}/{key}"

    def get(self, key: str) -> bytes:
        resp = self._client.get_object(self._bucket, key)
        try:
            return resp.read()
        finally:
            resp.close()
            resp.release_conn()

    def exists(self, key: str) -> bool:
        try:
            self._client.stat_object(self._bucket, key)
            return True
        except Exception:
            return False

    def presign_download(self, key: str) -> str:
        return self._signer.presigned_get_object(self._bucket, key)

    def healthcheck(self) -> bool:
        return bool(self._client.bucket_exists(self._bucket))

    def delete(self, key: str) -> None:
        self._client.remove_object(self._bucket, key)

    def delete_prefix(self, prefix: str) -> None:
        from minio.deleteobjects import DeleteObject

        objects = (
            DeleteObject(obj.object_name)
            for obj in self._client.list_objects(self._bucket, prefix=prefix, recursive=True)
        )
        for error in self._client.remove_objects(self._bucket, objects):
            raise RuntimeError(error.message)


def build_storage(
    backend: str,
    *,
    local_path: str = "./.data/storage",
    s3_endpoint: str = "",
    s3_access_key: str = "",
    s3_secret_key: str = "",
    s3_bucket: str = "cdap",
    s3_secure: bool = False,
    s3_public_endpoint: str = "",
) -> StorageBackend:
    if backend == "s3":
        return S3Storage(
            s3_endpoint, s3_access_key, s3_secret_key, s3_bucket, s3_secure, s3_public_endpoint
        )
    return LocalStorage(local_path)


def storage_from_settings() -> StorageBackend:
    from app.core.config import get_settings

    s = get_settings()
    return build_storage(
        s.storage_backend,
        local_path=s.local_storage_path,
        s3_endpoint=s.s3_endpoint,
        s3_access_key=s.s3_access_key,
        s3_secret_key=s.s3_secret_key,
        s3_bucket=s.s3_bucket,
        s3_secure=s.s3_secure,
        s3_public_endpoint=s.s3_public_endpoint,
    )


def key_from_uri(uri: str) -> str:
    """S3 uri (s3://bucket/key) → key；local 模式 uri 即路径，key 取顶层目录起的相对部分。

    T-FIX（Windows）：LocalStorage.put 在 Windows 上返回反斜杠路径，此前用正斜杠
    前缀查找会匹配失败，导致 key 被当成完整路径再次拼接（.data/storage/.data/storage/...）
    而 worker 读不到文件。此处统一把分隔符规范化后再提取。
    """
    if uri.startswith("s3://"):
        return uri.split("/", 3)[3]
    normalized = uri.replace("\\", "/")
    for prefix in ("datasets/", "runs/", "reports/"):
        idx = normalized.find(prefix)
        if idx >= 0:
            return normalized[idx:]
    return normalized
