output "vector_bucket" {
  description = "Name of the vector bucket. kb/build_index.py derives the same name."
  value       = aws_s3vectors_vector_bucket.kb.vector_bucket_name
}

output "docs_bucket" {
  description = "Name of the bucket with documents, embedding cache and manifests."
  value       = aws_s3_bucket.docs.bucket
}

# Every setting that decides who can reach the data, how it is kept and what the function may see, from
# configuration only. tests/stack.tftest.hcl compares it with tests/golden/settings.json.
output "settings" {
  description = "Settings of the buckets, parameters, function and log group."
  value = {
    vector_bucket = {
      name          = aws_s3vectors_vector_bucket.kb.vector_bucket_name
      force_destroy = aws_s3vectors_vector_bucket.kb.force_destroy
      sse_types     = [for encryption in aws_s3vectors_vector_bucket.kb.encryption_configuration : encryption.sse_type]
    }
    docs_bucket = {
      name          = aws_s3_bucket.docs.bucket
      force_destroy = aws_s3_bucket.docs.force_destroy
      policy        = jsondecode(aws_s3_bucket_policy.docs.policy)
      public_access_block = {
        block_public_acls       = aws_s3_bucket_public_access_block.docs.block_public_acls
        block_public_policy     = aws_s3_bucket_public_access_block.docs.block_public_policy
        ignore_public_acls      = aws_s3_bucket_public_access_block.docs.ignore_public_acls
        restrict_public_buckets = aws_s3_bucket_public_access_block.docs.restrict_public_buckets
      }
      object_ownership = aws_s3_bucket_ownership_controls.docs.rule[0].object_ownership
      sse_algorithms = [
        for rule in aws_s3_bucket_server_side_encryption_configuration.docs.rule :
        rule.apply_server_side_encryption_by_default[0].sse_algorithm
      ]
      versioning = aws_s3_bucket_versioning.docs.versioning_configuration[0].status
    }
    # The first values are not secret, but the provider marks every parameter value as sensitive.
    parameters = {
      for name, parameter in aws_ssm_parameter.kb : name => { type = parameter.type, first_value = local.parameters[name].value }
    }
    function = {
      name          = aws_lambda_function.search.function_name
      role          = aws_lambda_function.search.role
      handler       = aws_lambda_function.search.handler
      runtime       = aws_lambda_function.search.runtime
      architectures = aws_lambda_function.search.architectures
      memory_size   = aws_lambda_function.search.memory_size
      timeout       = aws_lambda_function.search.timeout
      environment   = aws_lambda_function.search.environment[0].variables
      log_group     = aws_lambda_function.search.logging_config[0].log_group
    }
    log_group = {
      name              = aws_cloudwatch_log_group.search.name
      retention_in_days = aws_cloudwatch_log_group.search.retention_in_days
    }
  }
}
