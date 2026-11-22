from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError,ClientError

from app.core.config import settings

logger = logging.getLogger(__name__)


class S3StorageError(Exception):
    """Rasied when an s3 Storage operation fails"""


def _check_key(key: str) -> None:
    if not key or ".." in key or key.startswith("/"):
        raise S3StorageError("Invalid storage key.")


class S3Storage:
    def __init__(self) ->None:
        self.bucket = settings.AWS_S3_BUCKET

        session = boto3.Session(
            profile_name = settings.AWS_PROFILE or None,
            region_name= settings.AWS_REGION,
        )
        self.client = session.client(
            "s3",
            endpoint_url=getattr(settings, "AWS_ENDPOINT_URL",None) or None,
            config=Config(
                connect_timeout=5,
                read_timeout=60,
                retries={"max_attempts": 3, "mode": "standard"},
            ),

        )
    async def upload_file(self, file: BinaryIO, *, key: str, content_type: str) -> None:
        """Upload a file object (pass UploadFile.file, already rewound)."""
        _check_key(key)
        try:
            await asyncio.to_thread(
                self.client.upload_fileobj,
                file,
                self.bucket,
                key,
                ExtraArgs={
                    "ContentType": content_type,
                    "ServerSideEncryption": "AES256",
                },
            )