# Configuration only. The tests read it; nothing else should.

output "governance_settings" {
  description = "What is registered, hidden, granted and opted in, and the reader's workgroup."
  value = {
    location = {
      arn      = aws_lakeformation_resource.table.arn
      role_arn = aws_lakeformation_resource.table.role_arn
      hybrid   = aws_lakeformation_resource.table.hybrid_access_enabled
    }
    filter = [for d in aws_lakeformation_data_cells_filter.hidden_column.table_data : {
      name     = d.name
      table    = "${d.database_name}.${d.table_name}"
      excluded = flatten([for w in d.column_wildcard : w.excluded_column_names])
      all_rows = length(flatten([for r in d.row_filter : r.all_rows_wildcard]))
    }]
    grants = {
      reader = {
        principal   = aws_lakeformation_permissions.reader.principal
        permissions = aws_lakeformation_permissions.reader.permissions
        grantable   = aws_lakeformation_permissions.reader.permissions_with_grant_option
        on          = [for f in aws_lakeformation_permissions.reader.data_cells_filter : "${f.database_name}.${f.table_name}/${f.name}"]
      }
      table_builder = {
        principal   = aws_lakeformation_permissions.table_builder.principal
        permissions = aws_lakeformation_permissions.table_builder.permissions
        grantable   = aws_lakeformation_permissions.table_builder.permissions_with_grant_option
        on          = [for l in aws_lakeformation_permissions.table_builder.data_location : l.arn]
      }
    }
    opt_in = {
      principals = [for p in aws_lakeformation_opt_in.reader.principal : p.data_lake_principal_identifier]
      tables     = flatten([for r in aws_lakeformation_opt_in.reader.resource_data : [for t in r.table : "${t.database_name}.${t.name}"]])
      databases  = sum([for r in aws_lakeformation_opt_in.reader.resource_data : try(length(r.database), 0)])
    }
    workgroup = {
      name       = aws_athena_workgroup.governance.name
      enforced   = aws_athena_workgroup.governance.configuration[0].enforce_workgroup_configuration
      scan_limit = aws_athena_workgroup.governance.configuration[0].bytes_scanned_cutoff_per_query
      managed    = aws_athena_workgroup.governance.configuration[0].managed_query_results_configuration[0].enabled
      tags       = aws_athena_workgroup.governance.tags
    }
  }
}
