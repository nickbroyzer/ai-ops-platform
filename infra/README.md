# Infrastructure

Two Terraform stacks in `us-east-2`.

| Stack | Applied by | Creates |
|---|---|---|
| `bootstrap/` | Nick's Mac, once, with `aws login` (short-term credentials, no access keys) | S3 state bucket, ECR repo `harbor-mcp`, GitHub OIDC provider, deploy role `harbor-supply-github-deploy`, $1 monthly budget alert |
| `aws/` | GitHub Actions on every push to `main`, through OIDC | DynamoDB table, SSM SecureString token, Lambda (container image) + Function URL, log group, IAM role for the function |

## Bootstrap (one time)

```bash
aws login --profile ai-ops                      # browser sign-in as nick-admin
export AWS_PROFILE=ai-ops
cd infra/bootstrap
terraform init
terraform apply -var "budget_email=<your email>"
```

Then move the bootstrap state into the bucket it created: uncomment `backend "s3" {}` in `main.tf` and run

```bash
terraform init -migrate-state \
  -backend-config="bucket=harbor-supply-tfstate-<account id>" \
  -backend-config="key=bootstrap/terraform.tfstate" \
  -backend-config="region=us-east-2" -backend-config="use_lockfile=true"
```

## Calling the live server

The token lives only in SSM. Fetch it into a shell variable; never paste it anywhere.

```bash
TOKEN="$(aws ssm get-parameter --profile ai-ops --name /harbor-supply/mcp-token --with-decryption --query Parameter.Value --output text)"
URL="$(cd infra/aws && terraform output -raw mcp_url)"   # or copy it from the deploy job log
curl -s -X POST "$URL" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' -H 'MCP-Protocol-Version: 2025-06-18' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"check_inventory","arguments":{"sku":"HS-BOLT-38"}}}'
```

Rotate the token: bump `token_version` in `aws/variables.tf` and push.

Two tokens (step 7, least privilege): `/harbor-supply/mcp-token` is the WRITE token (read + create tickets) and `/harbor-supply/mcp-read-token` is read-only.
Rotate the read token with `read_token_version`. `deploy/scripts/scope-check.sh` proves the difference against the live URL (tokens go in `READ_TOKEN` / `WRITE_TOKEN`, never on the command line).

## Azure (step 4)

| Stack | Applied by | Creates |
|---|---|---|
| `azure-bootstrap/` | Nick's Mac, once, after `az login` | resource groups, Terraform state storage (Entra-only), Key Vault, managed identity, provider registrations, GitHub OIDC app registration + role assignments |
| `azure/` | GitHub Actions on every push to `main`, through OIDC | Log Analytics workspace, Container Apps environment (Consumption), the Container App (scale to zero), the token secret in Key Vault |

```bash
az login --tenant <your-tenant>.onmicrosoft.com
cd infra/azure-bootstrap
terraform init            # first run with a local state, backend block commented out
terraform apply
# then uncomment `backend "azurerm" {}` in main.tf and migrate the state:
terraform init -migrate-state \
  -backend-config="resource_group_name=rg-harbor-tfstate" -backend-config="storage_account_name=harborsupplytf<sub8>" \
  -backend-config="container_name=tfstate" -backend-config="key=bootstrap/terraform.tfstate" -backend-config="use_azuread_auth=true"
```

Calling the live server (token only ever in a shell variable):

```bash
TOKEN="$(az keyvault secret show --vault-name kv-harbor-a4d8ecb7 --name mcp-token --query value -o tsv)"
URL="$(cd infra/azure && terraform output -raw mcp_url)"   # needs the backend init above, or copy it from the CI log
curl -s -X POST "$URL" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' -H 'MCP-Protocol-Version: 2025-06-18' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```
