"""
Generic Cloudflare R2 (S3-compatible) service for presigned direct-to-storage uploads.

Flow used across the app:
1. Client asks Django for a presigned PUT URL for a given key.
2. Client PUTs the file bytes directly to R2 using that URL.
3. Client notifies Django the upload finished; Django verifies the object
   exists and returns/stores a permanent public URL.

Configuration in settings (shared with the `videos` app's S3Service):
- AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY
- AWS_S3_BUCKET_NAME
- AWS_S3_REGION_NAME
- AWS_S3_ENDPOINT_URL (R2 account endpoint, e.g. https://<account_id>.r2.cloudflarestorage.com)
- AWS_S3_PRESIGNED_EXPIRY (default 3600)
- AWS_S3_PUBLIC_URL (public base URL for reading objects, e.g. R2 custom domain or r2.dev subdomain)
"""
import uuid
import logging
from datetime import datetime, timezone
from typing import Optional
from dataclasses import dataclass
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

logger = logging.getLogger(__name__)


@dataclass
class PresignedUploadResult:
    upload_url: str
    key: str
    bucket: str
    expires_in: int


def build_key(prefix: str, filename: str) -> str:
    """Build a unique, namespaced object key: {prefix}/{yyyy}/{mm}/{dd}/{uuid4}.{ext}"""
    date_prefix = datetime.now(timezone.utc).strftime('%Y/%m/%d')
    ext = filename.rsplit('.', 1)[-1].lower() if filename and '.' in filename else 'bin'
    return f"{prefix}/{date_prefix}/{uuid.uuid4()}.{ext}"


class R2Service:
    """Generic S3-compatible client for Cloudflare R2 presigned uploads."""

    def __init__(self):
        self.bucket = settings.AWS_S3_BUCKET_NAME
        self.region = settings.AWS_S3_REGION_NAME
        self.endpoint_url = settings.AWS_S3_ENDPOINT_URL
        self.presigned_expiry = settings.AWS_S3_PRESIGNED_EXPIRY
        self.public_base_url = settings.AWS_S3_PUBLIC_URL

        access_key = settings.AWS_ACCESS_KEY_ID
        secret_key = settings.AWS_SECRET_ACCESS_KEY

        if not self.bucket or not access_key or not secret_key:
            raise ImproperlyConfigured(
                "R2Service is misconfigured: AWS_S3_BUCKET_NAME, "
                "AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must all be set."
            )

        configuration = Config(
            signature_version='s3v4',
            retries={'max_attempts': 3, 'mode': 'standard'},
        )

        client_kwargs = {
            'service_name': 's3',
            'region_name': self.region,
            'aws_access_key_id': access_key,
            'aws_secret_access_key': secret_key,
            'config': configuration,
        }

        if self.endpoint_url:
            client_kwargs['endpoint_url'] = self.endpoint_url

        self._client = boto3.client(**client_kwargs)

    def generate_presigned_put(
        self,
        key: str,
        content_type: str,
        max_size: Optional[int] = None,
    ) -> PresignedUploadResult:
        """
        Generate a presigned URL for a direct browser PUT upload.

        When `max_size` is given, the exact object size is signed into the
        URL via `ContentLength`, so the client's PUT must send a
        `Content-Length` header matching that value or R2 will reject the
        request with a signature mismatch. This prevents an authenticated
        client from uploading a body larger than what it declared when the
        upload was initiated.
        """
        params = {
            'Bucket': self.bucket,
            'Key': key,
            'ContentType': content_type,
        }
        if max_size is not None:
            params['ContentLength'] = max_size

        try:
            presigned_url = self._client.generate_presigned_url(
                'put_object',
                Params=params,
                ExpiresIn=self.presigned_expiry,
            )
        except ClientError as e:
            logger.error(f"Failed to generate presigned URL for key {key}: {e}")
            raise

        logger.info(f"Generated presigned upload URL for key {key}")

        return PresignedUploadResult(
            upload_url=presigned_url,
            key=key,
            bucket=self.bucket,
            expires_in=self.presigned_expiry,
        )

    def check_object_exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as e:
            if e.response['Error']['Code'] == '404':
                return False
            raise

    def get_object_size(self, key: str) -> Optional[int]:
        try:
            response = self._client.head_object(Bucket=self.bucket, Key=key)
            return response.get('ContentLength')
        except ClientError:
            return None

    def delete_object(self, key: str) -> bool:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
            logger.info(f"Deleted R2 object: {key}")
            return True
        except ClientError as e:
            logger.error(f"Failed to delete R2 object {key}: {e}")
            return False

    def generate_presigned_get(
        self,
        key: str,
        filename: Optional[str] = None,
        expires_in: int = 300,
    ) -> str:
        """
        Short-lived signed GET URL for a private object. Used for files that
        must not be world-readable (assignment submissions/instructions).
        """
        params = {'Bucket': self.bucket, 'Key': key}
        if filename:
            safe = filename.replace('"', '')
            params['ResponseContentDisposition'] = f'attachment; filename="{safe}"'
        return self._client.generate_presigned_url(
            'get_object', Params=params, ExpiresIn=expires_in,
        )

    def public_url(self, key: str) -> str:
        """Build a permanent public URL for a stored object."""
        return f"{self.public_base_url}/{key}"
