# Every IAM role of Briefs 11 to 15, applied by the owner. The format is in policies/README.md.
#
#   brief-NN/bootstrap/roles.yaml                            the roles of a brief and who may assume them
#   brief-NN/bootstrap/policies/<role>.json.tftpl            the policy of such a role
#   brief-NN/bootstrap/policies/<role>.brief-NN.json.tftpl   a part: what a brief adds to any other role
#
# A part of rl-data-ci-apply or rl-data-ci-plan becomes a managed policy of its own; every other part is
# merged into the one inline policy of its role. The exclusive resources remove whatever was added outside
# Terraform. bootstrap/rules.py checks the golden files for what must never be in here.

data "aws_caller_identity" "current" {}

# projekt41 owns the provider. It is read here, never managed.
data "aws_iam_openid_connect_provider" "github" {
  url = "https://${local.oidc_host}"
}

locals {
  partition  = "aws"
  region     = "eu-north-1"
  account_id = data.aws_caller_identity.current.account_id
  path       = "/rl/data/"

  oidc_host = "token.actions.githubusercontent.com"
  # The numeric IDs do not change when the owner or the repository is renamed.
  github_sub = "repo:pdobesh@354404008/project51@1508367298:"
  workflows  = "pdobesh/project51/.github/workflows"

  template_vars = {
    partition        = local.partition
    region           = local.region
    account_id       = local.account_id
    raw_bucket       = "rl-data-raw-${local.account_id}-${local.region}"
    lake_bucket      = "rl-data-lake-${local.account_id}-${local.region}"
    results_bucket   = "rl-data-athena-results-${local.account_id}-${local.region}"
    kb_vector_bucket = "rl-data-kb-${local.account_id}-${local.region}"
    kb_docs_bucket   = "rl-data-kb-docs-${local.account_id}-${local.region}"
    state_bucket     = "tfstate-${local.account_id}-${local.region}"
  }

  # --- what the briefs hand in --------------------------------------------------------------------

  folders = {
    for brief in ["11", "12", "13", "14", "15"] : brief => "${path.module}/../../brief-${brief}/bootstrap"
  }

  role_files = {
    for brief, folder in local.folders : brief => yamldecode(templatefile("${folder}/roles.yaml", local.template_vars))
  }

  handed_in = merge([
    for brief, file in local.role_files : {
      for name, role in file.roles : name => {
        description = role.description
        template    = "${local.folders[brief]}/policies/${name}.json.tftpl"
        trust       = flatten([role.trust]) # one entry or a list of entries
      }
    }
  ]...)

  # Not approved yet: held-back.yaml. Everything below sees only the other roles.
  held_back = yamldecode(file("${path.module}/${var.held_back_file}")).held_back
  roles     = { for name, role in local.handed_in : name => role if !contains(keys(local.held_back), name) }

  parts = merge([
    for brief, folder in local.folders : {
      for file in fileset("${folder}/policies", "*.brief-${brief}.json.tftpl") :
      "${trimsuffix(file, ".brief-${brief}.json.tftpl")}-brief-${brief}" => {
        role       = trimsuffix(file, ".brief-${brief}.json.tftpl")
        brief      = brief
        statements = jsondecode(templatefile("${folder}/policies/${file}", local.template_vars)).Statement
      }
    }
  ]...)

  with_managed_parts = ["rl-data-ci-apply", "rl-data-ci-plan"]
  managed_parts      = { for key, part in local.parts : key => part if contains(local.with_managed_parts, part.role) }

  # --- trust policies -----------------------------------------------------------------------------

  identities = {
    owner_read_only = { sid = "OwnerReadOnlyIdentities", arns = var.owner_read_only_arns }
    owner_operator  = { sid = "OwnerOperatorIdentities", arns = var.owner_operator_arns }
  }

  # A service that is not here fails the plan.
  service_sids = {
    "lambda.amazonaws.com"            = "LambdaService"
    "states.amazonaws.com"            = "StatesService"
    "events.amazonaws.com"            = "EventsService"
    "scheduler.amazonaws.com"         = "SchedulerService"
    "bedrock-agentcore.amazonaws.com" = "AgentCoreGateway"
  }

  trust_statements = {
    for name, role in local.roles : name => concat(
      [
        for t in role.trust : {
          Sid       = local.identities[t.identities].sid
          Effect    = "Allow"
          Principal = { AWS = local.identities[t.identities].arns }
          Action    = "sts:AssumeRole"
        } if can(t.identities)
      ],
      [
        for t in role.trust : merge(concat(
          [{
            Sid       = local.service_sids[t.service]
            Effect    = "Allow"
            Principal = { Service = t.service }
            Action    = "sts:AssumeRole"
          }],
          # Exact ARNs are compared with StringEquals. Only a pattern needs ArnLike.
          [
            for s in [t] : {
              Condition = {
                StringEquals = { "aws:SourceAccount" = local.account_id, "aws:SourceArn" = s.source_arn }
              }
            } if can(s.source_arn) && !strcontains(jsonencode(try(s.source_arn, "")), "*")
          ],
          [
            for s in [t] : {
              Condition = {
                StringEquals = { "aws:SourceAccount" = local.account_id }
                ArnLike      = { "aws:SourceArn" = s.source_arn }
              }
            } if can(s.source_arn) && strcontains(jsonencode(try(s.source_arn, "")), "*")
          ],
        )...) if can(t.service)
      ],
      [
        for g in [for t in role.trust : t.github if can(t.github)] : {
          Sid       = can(g.environment) ? "GitHubEnvironment" : can(g.event) ? "GitHubPullRequest" : "GitHubMain"
          Effect    = "Allow"
          Principal = { Federated = data.aws_iam_openid_connect_provider.github.arn }
          Action    = "sts:AssumeRoleWithWebIdentity"
          Condition = {
            StringEquals = {
              for claim, value in merge(concat(
                [{
                  aud = "sts.amazonaws.com"
                  sub = "${local.github_sub}${can(g.environment) ? "environment:${g.environment}" : can(g.event) ? g.event : "ref:${g.ref}"}"
                }],
                # A pull request runs its own copy of the workflow file, so only the name can be pinned.
                [for p in [g] : { workflow = p.workflow } if can(p.event)],
                [
                  for m in [g] : {
                    job_workflow_ref = "${local.workflows}/${m.workflow_file}@${m.ref}"
                    ref              = m.ref
                  } if !can(m.event)
                ],
              )...) : "${local.oidc_host}:${claim}" => value
            }
          }
        }
      ],
    )
  }

  # --- iam:PassRole, only for rl-data-ci-apply (PLAN.md 10.6) ----------------------------------------

  # Every pair of a service and a role that trusts it. The second condition is a second net: rules.py
  # already refuses a service in the trust of these roles.
  passes = flatten([
    for name, role in local.roles : [
      for t in role.trust : { role = name, service = t.service }
      if can(t.service) && !can(regex("^rl-data-(ci-.+|operator|agent|eval)$", name))
    ]
  ])

  role_arn_prefix = "arn:${local.partition}:iam::${local.account_id}:role${local.path}"

  # A function has the name of its role. These functions run under the role of another one.
  more_functions = {
    "rl-data-tool-metric" = ["rl-data-fn-boundary", "rl-data-tool-sql"]
  }

  pass_statements = concat(
    [
      for pass in local.passes : {
        Sid      = "Pass${replace(title(replace(pass.role, "-", " ")), " ", "")}"
        Effect   = "Allow"
        Action   = "iam:PassRole"
        Resource = "${local.role_arn_prefix}${pass.role}"
        Condition = {
          StringEquals = { "iam:PassedToService" = pass.service }
          ArnEquals = {
            "iam:AssociatedResourceArn" = [
              for function in concat([pass.role], lookup(local.more_functions, pass.role, [])) :
              "arn:${local.partition}:lambda:${local.region}:${local.account_id}:function:${function}"
            ]
          }
        }
      } if pass.service == "lambda.amazonaws.com"
    ],
    [
      for service in sort(distinct([for pass in local.passes : pass.service if pass.service != "lambda.amazonaws.com"])) : {
        Sid       = "PassTo${local.service_sids[service]}"
        Effect    = "Allow"
        Action    = "iam:PassRole"
        Resource  = [for pass in local.passes : "${local.role_arn_prefix}${pass.role}" if pass.service == service]
        Condition = { StringEquals = { "iam:PassedToService" = service } }
      }
    ],
    [
      {
        Sid         = "DenyPassingAnyOtherRole"
        Effect      = "Deny"
        Action      = "iam:PassRole"
        NotResource = [for name in sort(distinct(local.passes[*].role)) : "${local.role_arn_prefix}${name}"]
      }
    ],
  )

  # --- inline policies ----------------------------------------------------------------------------

  inline_statements = {
    for name, role in local.roles : name => concat(
      jsondecode(templatefile(role.template, local.template_vars)).Statement,
      flatten([for s in [local.pass_statements] : s if name == "rl-data-ci-apply"]),
      flatten([for key, part in local.parts : part.statements if part.role == name && !contains(local.with_managed_parts, name)]),
    )
  }
}

resource "aws_iam_role" "this" {
  for_each = local.roles

  name                 = each.key
  path                 = local.path
  description          = each.value.description
  max_session_duration = 3600
  assume_role_policy   = jsonencode({ Version = "2012-10-17", Statement = local.trust_statements[each.key] })

  lifecycle {
    precondition {
      condition     = length(local.trust_statements[each.key]) == length(each.value.trust) && length(each.value.trust) > 0
      error_message = "${each.key}: every entry of `trust` is exactly one of identities, service or github."
    }
    precondition {
      condition     = sum([for file in local.role_files : length(file.roles)]) == length(local.handed_in)
      error_message = "Two briefs define a role with the same name."
    }
  }
}

resource "aws_iam_role_policy" "this" {
  for_each = local.roles

  name   = each.key
  role   = aws_iam_role.this[each.key].name
  policy = jsonencode({ Version = "2012-10-17", Statement = local.inline_statements[each.key] })

  lifecycle {
    # The same rules as in rules.py, here too: a part must not get past the owner's apply.
    precondition {
      condition = alltrue(flatten([
        for part in local.parts : [
          for s in part.statements :
          s.Effect == "Allow" && can(s.Action) && alltrue([for a in flatten([try(s.Action, "")]) : !startswith(lower(a), "iam:") && !strcontains(a, "*")])
        ]
      ]))
      error_message = "A part (<role>.brief-NN.json.tftpl) holds Allow statements only, with no IAM action and no wildcard in an action."
    }
  }
}

resource "aws_iam_role_policies_exclusive" "this" {
  for_each = local.roles

  role_name    = aws_iam_role.this[each.key].name
  policy_names = [aws_iam_role_policy.this[each.key].name]
}

resource "aws_iam_policy" "part" {
  for_each = local.managed_parts

  name        = each.key
  path        = local.path
  description = "Brief ${each.value.brief}: what its stack needs in ${each.value.role}. Allow only; the Deny statements are in the role."
  policy      = jsonencode({ Version = "2012-10-17", Statement = each.value.statements })

}

resource "aws_iam_role_policy_attachments_exclusive" "this" {
  for_each = local.roles

  role_name   = aws_iam_role.this[each.key].name
  policy_arns = [for key, part in local.managed_parts : aws_iam_policy.part[key].arn if part.role == each.key]

  # The Deny statements are in place before a managed policy is attached.
  depends_on = [aws_iam_role_policies_exclusive.this]

  lifecycle {
    precondition {
      condition     = length(setsubtract([for part in local.parts : part.role], keys(local.handed_in))) == 0
      error_message = "A part names a role that no roles.yaml has."
    }
  }
}
