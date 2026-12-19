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
