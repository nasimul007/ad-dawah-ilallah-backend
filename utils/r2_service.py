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
from datetime import datetime
from typing import Optional
from dataclasses import dataclass
from decouple import config
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from django.conf import settings

logger = logging.getLogger(__name__)


@dataclass
class PresignedUploadResult:
    upload_url: str
    key: str
    bucket: str
    expires_in: int


def build_key(prefix: str, filename: str) -> str:
    """Build a unique, namespaced object key: {prefix}/{yyyy}/{mm}/{dd}/{uuid4}.{ext}"""
    date_prefix = datetime.utcnow().strftime('%Y/%m/%d')
    ext = filename.rsplit('.', 1)[-1].lower() if filename and '.' in filename else 'bin'
    return f"{prefix}/{date_prefix}/{uuid.uuid4()}.{ext}"


class R2Service:
    """Generic S3-compatible client for Cloudflare R2 presigned uploads."""

    def __init__(self):
        self.bucket = config( 'BUCKET_NAME', None)
        self.region = config( 'AWS_S3_REGION_NAME', 'auto')
        self.endpoint_url = config( 'R2_ENDPOINT_URL', None)
        self.presigned_expiry = config( 'AWS_S3_PRESIGNED_EXPIRY', 3600)
        self.public_base_url = config( 'R2_PUBLIC_URL_BASE', '').rstrip('/')

        configuration = Config( 
            signature_version='s3v4',
            retries={'max_attempts': 3, 'mode': 'standard'},
        )

        client_kwargs = {
            'service_name': 's3',
            'region_name': 'auto',
            'aws_access_key_id': config( 'R2_ACCESS_KEY_ID', None),
            'aws_secret_access_key': config( 'R2_SECRET_ACCESS_KEY', None),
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
        """Generate a presigned URL for a direct browser PUT upload."""
        params = {
            'Bucket': self.bucket,
            'Key': key,
            'ContentType': content_type,
        }

        try:
            print("--------------------------------------------------------")
            print(self.endpoint_url)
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

    def public_url(self, key: str) -> str:
        """Build a permanent public URL for a stored object."""
        return f"{self.public_base_url}/{key}"
