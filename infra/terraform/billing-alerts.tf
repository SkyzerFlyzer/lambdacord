# Alert-only budgets and standard-resolution alarms are free; see
# https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/.
resource "aws_sns_topic" "billing_alerts" {
  count = var.billing_alert_email != "" ? 1 : 0
  name  = "${var.project_name}-billing-alerts"
}

resource "aws_sns_topic_subscription" "billing_alerts_email" {
  count     = var.billing_alert_email != "" ? 1 : 0
  topic_arn = aws_sns_topic.billing_alerts[0].arn
  protocol  = "email"
  endpoint  = var.billing_alert_email
}

resource "aws_budgets_budget" "zero_spend" {
  count        = var.billing_alert_email != "" ? 1 : 0
  name         = "${var.project_name}-zero-spend"
  budget_type  = "COST"
  limit_amount = "1.00"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 1
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.billing_alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 1
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.billing_alert_email]
  }
}

resource "aws_cloudwatch_metric_alarm" "ingress_throttles" {
  count               = var.billing_alert_email != "" ? 1 : 0
  alarm_name          = "${var.project_name}-ingress-throttles"
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [local.billing_alerts_topic_arn]

  dimensions = {
    FunctionName = "discord-interactions"
  }
}
