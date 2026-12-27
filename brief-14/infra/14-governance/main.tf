# Lake Formation in hybrid access mode (BRIEF.md, SHOULD): one data cells filter hides one column of one core
# table from one role. Everything else in the account stays on IAM. Sources and reasons: README.md.
#
# This has nothing to do with the boundary of rl_serve. That one is IAM alone (14-serve), and no resource here
# names rl_serve, its prefix serve/ or the role of the metric tool.
#
# Not here, on purpose:
#   - the resource aws_lakeformation_data_lake_settings: it replaces the whole settings of the account, the
#     administrators and the defaults for new tables included. The settings are only read.
#   - any grant or revoke for IAMAllowedPrincipals: that group is what keeps every other role on IAM.
#   - IAM roles: the shared bootstrap of Brief 11 owns every role under /rl/data/.

# true only for a destroy after the table is gone: reading a missing table would stop the destroy plan.
variable "table_gone" {
  description = "Only for terraform destroy when the core table no longer exists. An apply with it stops."
  type        = bool
  default     = false
}

data "aws_caller_identity" "current" {}

# The owner applies this stack by hand (brief-11/ci/stacks.sh), so the administrator to look for is the caller.
data "aws_iam_session_context" "current" {
  arn = data.aws_caller_identity.current.arn
}

data "aws_s3_bucket" "lake" {
  bucket = "rl-data-lake-${local.account_id}-${local.region}"
}

# dbt creates the table. The filter needs it, and so do the checks below.
data "aws_glue_catalog_table" "core" {
  count         = var.table_gone ? 0 : 1
  database_name = local.names.database
  name          = local.names.table
}

data "aws_lakeformation_data_lake_settings" "current" {}

locals {
  region     = "eu-north-1"
  partition  = "aws"
  account_id = data.aws_caller_identity.current.account_id

  # Also the provider's default_tags; repeated on the resource for the tests, as in 14-serve. Only the
  # workgroup takes tags: Lake Formation resources have none.
  tags = {
    Project   = "aws-reliability-lab"
    Repo      = "project51"
    ManagedBy = "14-governance"
  }

  # One file for this stack and for tools/governance_matrix.py.
  names = jsondecode(file("${path.module}/governance.json"))

  role_arn_prefix = "arn:${local.partition}:iam::${local.account_id}:role/rl/data"
  reader_arn      = "${local.role_arn_prefix}/${local.names.reader_role}"

  # The one table, never the bucket or tables/: hybrid mode still asks for a data location permission from
  # everyone who creates a table under a registered location, opted in or not.
  table_prefix = "tables/${local.names.database}/${local.names.table}"

  # What an account that never used Lake Formation has: new databases and tables belong to IAM.
  iam_default = jsonencode([{ permissions = ["ALL"], principal = "IAM_ALLOWED_PRINCIPALS" }])

  defaults = {
    for kind, blocks in {
      database = data.aws_lakeformation_data_lake_settings.current.create_database_default_permissions
      table    = data.aws_lakeformation_data_lake_settings.current.create_table_default_permissions
    } : kind => jsonencode([for b in blocks : { permissions = tolist(b.permissions), principal = b.principal }])
  }
}

resource "aws_lakeformation_resource" "table" {
  arn                   = "arn:${local.partition}:s3:::${data.aws_s3_bucket.lake.bucket}/${local.table_prefix}"
  role_arn              = "${local.role_arn_prefix}/${local.names.location_role}"
  hybrid_access_enabled = true

  lifecycle {
    # Preconditions are not checked on destroy, so this stops every other use of the variable.
    precondition {
      condition     = !var.table_gone
      error_message = "table_gone is only for terraform destroy: without the table nothing can be checked."
    }

    # dbt drops and creates core tables. If the defaults had changed, a rebuilt table would come back without
    # IAMAllowedPrincipals, and every role of the project would lose it.
    precondition {
      condition     = local.defaults.database == local.iam_default && local.defaults.table == local.iam_default
      error_message = "The account's defaults for new databases or tables are not 'IAM only'. Somebody else uses Lake Formation here: stop and ask the owner."
    }

    # Only a data lake administrator can opt a principal in. Without this check the apply stops half-way.
    precondition {
      condition     = contains(data.aws_lakeformation_data_lake_settings.current.admins, data.aws_iam_session_context.current.issuer_arn)
      error_message = "The identity that applies is not a data lake administrator. The owner adds it by hand (README.md, step 2)."
    }

    precondition {
      condition = var.table_gone ? true : startswith(
        data.aws_glue_catalog_table.core[0].storage_descriptor[0].location,
        "s3://${data.aws_s3_bucket.lake.bucket}/${local.table_prefix}/"
      )
      error_message = "The table does not lie under the location this stack registers, so the filter would not protect it."
    }

    precondition {
      condition = var.table_gone ? true : contains(
        [for c in data.aws_glue_catalog_table.core[0].storage_descriptor[0].columns : c.name], local.names.hidden_column
      )
      error_message = "The table has no column with the name of the hidden one. After a rename the filter would hide nothing."
    }
  }
}

# Without this grant the next dbt deployment could not rebuild the table: creating a table under a registered
# location needs it even from a role that is not opted in. It gives no access to data.
resource "aws_lakeformation_permissions" "table_builder" {
  principal   = "${local.role_arn_prefix}/${local.names.table_builder_role}"
  permissions = ["DATA_LOCATION_ACCESS"]

  data_location {
    arn = aws_lakeformation_resource.table.arn
  }
}

resource "aws_lakeformation_data_cells_filter" "hidden_column" {
  table_data {
    database_name    = local.names.database
    name             = local.names.filter
    table_catalog_id = local.account_id
    table_name       = local.names.table

    # An exclude list, so exactly one column is hidden. A new column is visible at once.
    column_wildcard {
      excluded_column_names = [local.names.hidden_column]
    }

    row_filter {
      all_rows_wildcard {}
    }
  }

  depends_on = [aws_lakeformation_resource.table]
}

# SELECT on the filter and nothing on the table: a second, wider grant would show the column again.
resource "aws_lakeformation_permissions" "reader" {
  principal   = local.reader_arn
  permissions = ["SELECT"]

  data_cells_filter {
    database_name    = local.names.database
    name             = aws_lakeformation_data_cells_filter.hidden_column.table_data[0].name
    table_catalog_id = local.account_id
    table_name       = local.names.table
  }
}

# From here on Lake Formation decides for this role and this table, and for nobody and nothing else. Last on
# the way up and first on the way down. Without it the reader has no access at all: its IAM policy has no S3.
resource "aws_lakeformation_opt_in" "reader" {
  principal {
    data_lake_principal_identifier = local.reader_arn
  }

  resource_data {
    table {
      catalog_id    = local.account_id
      database_name = local.names.database
      name          = local.names.table
    }
  }

  depends_on = [aws_lakeformation_permissions.reader, aws_lakeformation_permissions.table_builder]
}

# A workgroup of its own: whoever may use a workgroup can read the results of every query in it. If a role that
# sees the column shared this one, its results would show the reader what the filter hides.
resource "aws_athena_workgroup" "governance" {
  name          = local.names.workgroup
  description   = "Queries of ${local.names.reader_role} for the Lake Formation matrix (project51, Brief 14)."
  state         = "ENABLED"
  force_destroy = true

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = false
    bytes_scanned_cutoff_per_query     = 100000000

    # No result bucket, so the reader needs no S3 permission at all.
    managed_query_results_configuration {
      enabled = true
    }

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }
  }

  tags = local.tags
}
