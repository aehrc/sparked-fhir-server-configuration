# The bucket the Smile CDR pod copies its customerlib files from at startup (the
# chart's copyFiles.customerlib, see smile/module-config/simplified-multinode.yaml):
# the AU PS generator jars and the AU PS 1.1.0-draft staging package.
#
# Single-purpose on purpose. The IRSA role's s3_read_buckets grant (GetObject
# and ListBucket) covers each named bucket whole, so these files get a bucket of
# their own and the grant names only what Smile reads (least privilege; they
# used to share a bucket with unrelated infrastructure files under smile/).
#
# Explicit resources rather than terraform-aws-modules/s3-bucket, for the same
# reason as the shared bucket's own Terraform in aehrc/sparked-infrastructure
# terraform-backend/state-bucket.tf, whose settings this mirrors: prevent_destroy
# is a lifecycle meta-argument and cannot be passed into a module. It matters
# here for a second reason. S3 bucket names are global, and this one is
# committed in a public repository and copied onto Smile's classpath: if the
# bucket were ever deleted, anyone could create one with the same name, and a
# pod pointed at it would load whatever jar they put there.
#
# Not the sdh-deps module's own s3_buckets input either. That path adds an
# s3Buckets block to the module's Helm values (which the Argo CD Application
# does not render, so scripts/smile_argo_check.py values would report a
# difference), a customer managed KMS key, and a bucket policy that denies
# object reads to the Terraform deployer, which breaks refreshing the
# aws_s3_object uploads in main.tf.
#
# The name follows the module's own convention for buckets it creates,
# "<name>-<alias>-<resourcenames_suffix>", with the copyFiles destination as the
# alias. It is committed as a literal in simplified-multinode.yaml because the
# Argo CD Application cannot template it; check "smile_jar_bucket_matches_values"
# in main.tf warns when the two part.

locals {
  customerlib_bucket_name = "${var.name}-customerlib-${var.resourcenames_suffix}"
}

resource "aws_s3_bucket" "customerlib" {
  bucket = local.customerlib_bucket_name

  tags = merge(local.tags, { Name = local.customerlib_bucket_name })

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "customerlib" {
  bucket = aws_s3_bucket.customerlib.id

  versioning_configuration {
    status = "Enabled"
  }
}

# SSE-S3 with a bucket key, as on the shared bucket. The jars are public release
# artifacts (aehrc/sparked-fhir-operations) and the AU PS package is HL7 AU's
# public staging build; a customer managed key would only add a kms:Decrypt
# grant the IRSA role does not otherwise need.
resource "aws_s3_bucket_server_side_encryption_configuration" "customerlib" {
  bucket = aws_s3_bucket.customerlib.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "customerlib" {
  bucket = aws_s3_bucket.customerlib.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "customerlib" {
  bucket = aws_s3_bucket.customerlib.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

data "aws_iam_policy_document" "customerlib_bucket" {
  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions = ["s3:*"]

    resources = [
      aws_s3_bucket.customerlib.arn,
      "${aws_s3_bucket.customerlib.arn}/*",
    ]

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "customerlib" {
  bucket = aws_s3_bucket.customerlib.id
  policy = data.aws_iam_policy_document.customerlib_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.customerlib]
}

# Every jar version has its own key, so a noncurrent version only appears when a
# key is overwritten. Keep those long enough to roll back, then let them go.
resource "aws_s3_bucket_lifecycle_configuration" "customerlib" {
  bucket = aws_s3_bucket.customerlib.id

  rule {
    id     = "expire-noncurrent-versions"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 90
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [aws_s3_bucket_versioning.customerlib]
}
