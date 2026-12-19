# One-time Azure setup, applied from Nick's Mac after `az login`.
# Creates what CI needs before it can deploy the Container App: the resource groups, the Terraform
# state storage, the Key Vault that will hold the MCP bearer token, a managed identity the app uses to read it,
# and GitHub's OIDC trust (an Entra app registration with a federated credential: no client secret exists).
# Nothing here has a monthly fee. The expensive-by-default pieces (Container Registry, VNet, workload
# profiles with dedicated compute, Cosmos DB) are deliberately absent.

terraform {
  required_version = ">= 1.11"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.81" }
    azuread = { source = "hashicorp/azuread", version = "~> 3.10" }
  }
  # State lives in the storage account this stack creates (migrated after the first apply; see infra/README.md).
  backend "azurerm" {}
}

provider "azurerm" {
  subscription_id                 = var.subscription_id
  resource_provider_registrations = "none" # registered explicitly below
  storage_use_azuread             = true
  features {}
}

provider "azuread" {}

data "azurerm_client_config" "current" {}

locals {
  tags       = { project = "ai-ops-platform", managed_by = "terraform", stack = "azure-bootstrap" }
  sub8       = substr(replace(var.subscription_id, "-", ""), 0, 8)
  state_sa   = "harborsupplytf${local.sub8}"
  vault_name = "kv-harbor-${local.sub8}"
}

# ---- Resource providers the app stack needs (CI cannot register them: that is subscription scope) --------

resource "azurerm_resource_provider_registration" "app" {
  for_each = toset(["Microsoft.App", "Microsoft.OperationalInsights", "Microsoft.KeyVault", "Microsoft.ManagedIdentity", "Microsoft.Storage"])
  name     = each.key
}

# ---- Resource groups -------------------------------------------------------

resource "azurerm_resource_group" "state" {
  name     = "rg-harbor-tfstate"
  location = var.location
  tags     = local.tags
}

resource "azurerm_resource_group" "app" {
  name     = "rg-harbor-supply"
  location = var.location
  tags     = local.tags
}

# ---- Terraform state -------------------------------------------------------

resource "azurerm_storage_account" "state" {
  name                            = local.state_sa
  resource_group_name             = azurerm_resource_group.state.name
  location                        = azurerm_resource_group.state.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  account_kind                    = "StorageV2"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false # Entra ID only: no account keys to leak
  tags                            = local.tags
  depends_on                      = [azurerm_resource_provider_registration.app]

  blob_properties {
    versioning_enabled = true
    delete_retention_policy { days = 7 }
    container_delete_retention_policy { days = 7 }
  }
}

resource "azurerm_storage_container" "state" {
  name                  = "tfstate"
  storage_account_id    = azurerm_storage_account.state.id
  container_access_type = "private"
}

# Nick's own sign-in needs data access to migrate the bootstrap state into the container.
resource "azurerm_role_assignment" "me_state" {
  scope                = azurerm_storage_container.state.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = data.azurerm_client_config.current.object_id
}

# ---- Key Vault for the MCP token -------------------------------------------
# Standard tier has no monthly fee (about $0.03 per 10,000 operations; this app makes a handful per deploy).
# RBAC mode, no access policies. The secret itself is created by the app stack as a write-only value.

resource "azurerm_key_vault" "app" {
  name                       = local.vault_name
  resource_group_name        = azurerm_resource_group.app.name
  location                   = azurerm_resource_group.app.location
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  soft_delete_retention_days = 7
  purge_protection_enabled   = false
  tags                       = local.tags
  depends_on                 = [azurerm_resource_provider_registration.app]
}

# The identity the Container App uses to read the token from the vault.
resource "azurerm_user_assigned_identity" "app" {
  name                = "id-harbor-mcp"
  resource_group_name = azurerm_resource_group.app.name
  location            = azurerm_resource_group.app.location
  tags                = local.tags
  depends_on          = [azurerm_resource_provider_registration.app]
}

resource "azurerm_role_assignment" "app_reads_token" {
  scope                = azurerm_key_vault.app.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

# ---- GitHub Actions OIDC (no client secret) --------------------------------

resource "azuread_application" "deploy" {
  display_name = "harbor-supply-github-deploy"
}

resource "azuread_service_principal" "deploy" {
  client_id = azuread_application.deploy.client_id
}

# Only workflows running on the main branch of this one repository (immutable-ID subject, see D16).
resource "azuread_application_federated_identity_credential" "github_main" {
  application_id = azuread_application.deploy.id
  display_name   = "github-actions-main"
  issuer         = "https://token.actions.githubusercontent.com"
  subject        = "${var.github_sub_prefix}:ref:refs/heads/main"
  audiences      = ["api://AzureADTokenExchange"]
}

# Least privilege: Contributor on the app resource group only (not the subscription), data access to the
# state container and the token vault. It cannot create role assignments, so it cannot widen its own access.
resource "azurerm_role_assignment" "deploy_rg" {
  scope                = azurerm_resource_group.app.id
  role_definition_name = "Contributor"
  principal_id         = azuread_service_principal.deploy.object_id
}

resource "azurerm_role_assignment" "deploy_state" {
  scope                = azurerm_storage_container.state.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azuread_service_principal.deploy.object_id
}

resource "azurerm_role_assignment" "deploy_vault" {
  scope                = azurerm_key_vault.app.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = azuread_service_principal.deploy.object_id
}

# ---- Cost guard ------------------------------------------------------------
# Nick already has a $1 monthly budget alert on the subscription, so none is created here.

# Nick's own sign-in can read the token to try the live endpoint by hand (Owner alone has no vault data access).
resource "azurerm_role_assignment" "me_vault" {
  scope                = azurerm_key_vault.app.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = data.azurerm_client_config.current.object_id
}
