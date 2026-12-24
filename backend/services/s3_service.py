import boto3
from botocore.exceptions import ClientError, BotoCoreError
from utils.config import settings
from utils.logging import get_logger

logger = get_logger(__name__)


def get_s3_client():
    """
    Create and return an S3 client configured with AWS credentials from settings.

    Returns:
        boto3.client: Configured S3 client instance
    """
    return boto3.client(
        "s3",
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID or None,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY or None,
        region_name=settings.AWS_REGION,
    )


def download_file_from_s3(s3_key: str) -> bytes:
    """
    Download a file from S3 bucket.

    Args:
        s3_key: The S3 key (path) of the file to download

    Returns:
        bytes: The file content as bytes

    Raises:
        ClientError: If the S3 download fails
        BotoCoreError: If there's a low-level boto3 issue
    """
    try:
        client = get_s3_client()
        response = client.get_object(Bucket=settings.S3_BUCKET_NAME, Key=s3_key)
        content = response["Body"].read()
        logger.info("s3_download_success", key=s3_key, bucket=settings.S3_BUCKET_NAME, size_bytes=len(content))
        return content
    except (ClientError, BotoCoreError) as exc:
        logger.error("s3_download_failed", key=s3_key, bucket=settings.S3_BUCKET_NAME, error=str(exc), exc_info=True)
        raise
