data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

locals {
  billing_alerts_topic_arn = var.billing_alert_email != "" ? aws_sns_topic.billing_alerts[0].arn : null
  common_tags = merge(
    {
      Project   = var.project_name
      ManagedBy = "Terraform"
    },
    var.tags
  )

  zip_root = abspath("${path.module}/../../packaged-lambdas")

  router_functions = {
    "discord-interactions" = {
      zip_path = "${local.zip_root}/discord-interactions.zip"
      environment = merge(
        {
          DISCORD_PUBLIC_KEY = var.discord_public_key
        },
        local.discord_ephemeral_defer_routes == "" ? {} : {
          DISCORD_EPHEMERAL_DEFER_ROUTES = local.discord_ephemeral_defer_routes
        },
        local.discord_ephemeral_defer_modal_routes == "" ? {} : {
          DISCORD_EPHEMERAL_DEFER_MODALS = local.discord_ephemeral_defer_modal_routes
        },
        local.discord_sync_response_routes == "" ? {} : {
          DISCORD_SYNC_RESPONSE_ROUTES = local.discord_sync_response_routes
        }
      )
    }
    "discord-application-command-handler" = {
      zip_path = "${local.zip_root}/discord-application-command-handler.zip"
      environment = merge(
        length(local.discord_command_route_overrides) == 0 ? {} : {
          DISCORD_COMMAND_ROUTES = jsonencode(local.discord_command_route_overrides)
        },
        length(local.discord_user_command_route_overrides) == 0 ? {} : {
          DISCORD_USER_COMMAND_ROUTES = jsonencode(local.discord_user_command_route_overrides)
        },
        length(local.discord_message_command_route_overrides) == 0 ? {} : {
          DISCORD_MESSAGE_COMMAND_ROUTES = jsonencode(local.discord_message_command_route_overrides)
        }
      )
    }
    "discord-message-component-handler" = {
      zip_path = "${local.zip_root}/discord-message-component-handler.zip"
      environment = length(local.discord_component_route_overrides) == 0 ? {} : {
        DISCORD_COMPONENT_ROUTES = jsonencode(local.discord_component_route_overrides)
      }
    }
    "discord-modal-handler" = {
      zip_path    = "${local.zip_root}/discord-modal-handler.zip"
      environment = {}
    }
    "discord-autocomplete-handler" = {
      zip_path    = "${local.zip_root}/discord-autocomplete-handler.zip"
      environment = {}
    }
  }

  # Only command and component routers support route-map overrides.
  router_invoke_targets = {
    "discord-interactions" = [
      "discord-application-command-handler",
      "discord-message-component-handler",
      "discord-modal-handler",
      "discord-autocomplete-handler",
    ]
    "discord-application-command-handler" = concat(
      ["discord-cmd-*", "discord-usercmd-*", "discord-msgcmd-*"],
      values(local.discord_command_route_overrides),
      values(local.discord_user_command_route_overrides),
      values(local.discord_message_command_route_overrides),
    )
    "discord-message-component-handler" = concat(
      ["discord-component-*"], values(local.discord_component_route_overrides),
    )
    "discord-modal-handler"        = ["discord-modal-*"]
    "discord-autocomplete-handler" = ["discord-autocomplete-*"]
  }

  router_invoke_arns = {
    for router, targets in local.router_invoke_targets : router => distinct([
      for function_name in targets :
      "arn:${data.aws_partition.current.partition}:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${function_name}"
    ])
  }

  async_routers = toset([
    "discord-application-command-handler",
    "discord-message-component-handler",
    "discord-modal-handler",
  ])
}

data "aws_iam_policy_document" "lambda_assume_role" {
  statement {
    effect = "Allow"

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }

    actions = ["sts:AssumeRole"]
  }
}

resource "aws_iam_role" "router_lambda" {
  for_each           = local.router_functions
  name               = "${var.project_name}-${each.key}-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume_role.json
  tags               = local.common_tags
}

resource "aws_iam_role_policy_attachment" "router_basic_execution" {
  for_each   = local.router_functions
  role       = aws_iam_role.router_lambda[each.key].name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

data "aws_iam_policy_document" "router_lambda_invoke" {
  for_each = local.router_functions

  statement {
    effect = "Allow"
    actions = [
      "lambda:InvokeFunction",
    ]
    resources = local.router_invoke_arns[each.key]
  }
}

resource "aws_sqs_queue" "router_failures" {
  name                      = "${var.project_name}-router-failures"
  message_retention_seconds = 345600
  tags                      = local.common_tags
}

resource "aws_cloudwatch_metric_alarm" "router_failures" {
  count               = var.billing_alert_email != "" ? 1 : 0
  alarm_name          = "${var.project_name}-router-failures"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions          = { QueueName = aws_sqs_queue.router_failures.name }
  alarm_actions       = [local.billing_alerts_topic_arn]
}

data "aws_iam_policy_document" "router_lambda_failure_destination" {
  statement {
    effect    = "Allow"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.router_failures.arn]
  }
}

resource "aws_iam_role_policy" "router_lambda_failure_destination" {
  for_each = local.async_routers
  name     = "${var.project_name}-router-failure-destination"
  role     = aws_iam_role.router_lambda[each.key].id
  policy   = data.aws_iam_policy_document.router_lambda_failure_destination.json
}

resource "aws_iam_role_policy" "router_lambda_invoke" {
  for_each = local.router_functions
  name     = "${var.project_name}-router-lambda-invoke"
  role     = aws_iam_role.router_lambda[each.key].id
  policy   = data.aws_iam_policy_document.router_lambda_invoke[each.key].json
}

resource "aws_lambda_function" "router" {
  for_each = local.router_functions

  function_name                  = each.key
  role                           = aws_iam_role.router_lambda[each.key].arn
  filename                       = each.value.zip_path
  source_code_hash               = filebase64sha256(each.value.zip_path)
  runtime                        = var.lambda_runtime
  handler                        = "bootstrap"
  architectures                  = [var.lambda_architecture]
  memory_size                    = each.key == "discord-interactions" ? var.ingress_lambda_memory_size : var.router_lambda_memory_size
  timeout                        = each.key == "discord-interactions" ? var.ingress_lambda_timeout : var.router_lambda_timeout
  reserved_concurrent_executions = each.key == "discord-interactions" ? var.ingress_reserved_concurrency : null

  environment {
    variables = each.value.environment
  }

  tags = local.common_tags

  depends_on = [
    aws_iam_role_policy_attachment.router_basic_execution,
    aws_iam_role_policy.router_lambda_invoke,
  ]
}

resource "aws_cloudwatch_log_group" "router" {
  for_each = local.router_functions

  name              = "/aws/lambda/${each.key}"
  retention_in_days = var.log_retention_days
  tags              = local.common_tags
}

resource "aws_lambda_function_event_invoke_config" "async_router" {
  for_each = local.async_routers

  function_name                = aws_lambda_function.router[each.value].function_name
  maximum_event_age_in_seconds = 900
  maximum_retry_attempts       = 2

  destination_config {
    on_failure {
      destination = aws_sqs_queue.router_failures.arn
    }
  }

  depends_on = [
    aws_iam_role_policy.router_lambda_failure_destination,
  ]
}

resource "aws_lambda_function_url" "discord_interactions" {
  function_name      = aws_lambda_function.router["discord-interactions"].function_name
  authorization_type = "NONE"
}

resource "aws_lambda_permission" "discord_interactions_function_url" {
  statement_id           = "AllowPublicInvokeFromFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.router["discord-interactions"].function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "terraform_data" "discord_interactions_function_url_invoke_permission" {
  input = {
    function_name = aws_lambda_function.router["discord-interactions"].function_name
    region        = var.aws_region
    statement_id  = "AllowPublicInvokeFunctionFromFunctionUrl"
  }

  triggers_replace = [
    aws_lambda_function.router["discord-interactions"].function_name,
  ]

  provisioner "local-exec" {
    command = <<-EOT
      aws lambda remove-permission \
        --region '${self.input.region}' \
        --function-name '${self.input.function_name}' \
        --statement-id '${self.input.statement_id}' >/dev/null 2>&1 || true

      aws lambda add-permission \
        --region '${self.input.region}' \
        --function-name '${self.input.function_name}' \
        --statement-id '${self.input.statement_id}' \
        --action lambda:InvokeFunction \
        --principal '*' \
        --invoked-via-function-url >/dev/null
    EOT
  }

  provisioner "local-exec" {
    when    = destroy
    command = <<-EOT
      aws lambda remove-permission \
        --region '${self.input.region}' \
        --function-name '${self.input.function_name}' \
        --statement-id '${self.input.statement_id}' >/dev/null 2>&1 || true
    EOT
  }

  depends_on = [
    aws_lambda_function_url.discord_interactions,
  ]
}

resource "aws_dynamodb_table" "discord_idempotency" {
  count = var.discord_idempotency_table_enabled ? 1 : 0

  name           = "${var.project_name}-discord-idempotency"
  billing_mode   = "PROVISIONED"
  read_capacity  = var.discord_idempotency_read_capacity
  write_capacity = var.discord_idempotency_write_capacity
  hash_key       = "interaction_id"

  attribute {
    name = "interaction_id"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  tags = local.common_tags
}
