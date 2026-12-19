output "fqdn" { value = azurerm_container_app.mcp.ingress[0].fqdn }
output "mcp_url" {
  description = "MCP endpoint (Streamable HTTP)"
  value       = "https://${azurerm_container_app.mcp.ingress[0].fqdn}/mcp"
}
output "key_vault_name" { value = data.azurerm_key_vault.app.name }
output "token_secret_name" { value = azurerm_key_vault_secret.mcp_token.name }
output "app_name" { value = azurerm_container_app.mcp.name }
output "resource_group" { value = data.azurerm_resource_group.app.name }
output "log_analytics_workspace_id" { value = azurerm_log_analytics_workspace.app.workspace_id }
output "read_token_secret_name" { value = azurerm_key_vault_secret.mcp_read_token.name }
