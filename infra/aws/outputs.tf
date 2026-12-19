output "mcp_url" {
  description = "MCP endpoint (Streamable HTTP)"
  value       = "${trimsuffix(aws_lambda_function_url.mcp.function_url, "/")}/mcp"
}
output "function_url" { value = aws_lambda_function_url.mcp.function_url }
output "table_name" { value = aws_dynamodb_table.harbor.name }
output "token_parameter" { value = aws_ssm_parameter.mcp_token.name }
output "read_token_parameter" { value = aws_ssm_parameter.mcp_read_token.name }
