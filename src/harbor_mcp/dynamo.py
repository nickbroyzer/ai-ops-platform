"""DynamoDB backend: one table, partition key `pk` (entity kind), sort key `sk` (record id).

Items:
    pk=CUSTOMER|PRODUCT|ORDER|INVOICE|TICKET, sk=<id>, rec=<the record as a map>
    pk=IDEMPOTENCY, sk=<key>, fingerprint, ticket_id
    pk=COUNTER, sk=TICKET, n=<last ticket number>

Reads are a Query on one partition (the data set is small; no Scan anywhere).
The write is idempotent: a transaction puts the idempotency record and the ticket together,
and the idempotency put only succeeds if that key was never used.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from harbor_mcp.store import KINDS, SAMPLE_KEYS, IdempotencyConflict, TicketResult


def _to_dynamo(value: Any) -> Any:
    return json.loads(json.dumps(value), parse_float=Decimal)


def _from_dynamo(value: Any) -> Any:
    if isinstance(value, list):
        return [_from_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: _from_dynamo(v) for k, v in value.items()}
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


class DynamoBackend:
    def __init__(self, table_name: str, *, region_name: str | None = None, resource: Any = None) -> None:
        self._resource = resource or boto3.resource("dynamodb", region_name=region_name)
        self.table = self._resource.Table(table_name)
        self._client = self.table.meta.client

    # ---- reads -------------------------------------------------------------

    def items(self, kind: str) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        kwargs: dict[str, Any] = {"KeyConditionExpression": Key("pk").eq(kind)}
        while True:
            page = self.table.query(**kwargs)
            for item in page["Items"]:
                out[item["sk"]] = _from_dynamo(item["rec"])
            if "LastEvaluatedKey" not in page:
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def get(self, kind: str, item_id: str) -> dict[str, Any] | None:
        item = self.table.get_item(Key={"pk": kind, "sk": item_id}).get("Item")
        return None if item is None else _from_dynamo(item["rec"])

    # ---- write -------------------------------------------------------------

    def _existing(self, key: str, fingerprint: str) -> TicketResult | None:
        seen = self.table.get_item(Key={"pk": "IDEMPOTENCY", "sk": key}, ConsistentRead=True).get("Item")
        if seen is None:
            return None
        if seen["fingerprint"] != fingerprint:
            raise IdempotencyConflict("idempotency_key was already used for a different ticket request")
        ticket = self.get("TICKET", seen["ticket_id"])
        return TicketResult(ticket, created=False)

    def create_ticket_once(self, key: str, fingerprint: str, fields: dict[str, Any]) -> TicketResult:
        existing = self._existing(key, fingerprint)
        if existing is not None:
            return existing

        counter = self.table.update_item(
            Key={"pk": "COUNTER", "sk": "TICKET"},
            UpdateExpression="ADD n :one",
            ExpressionAttributeValues={":one": 1},
            ReturnValues="UPDATED_NEW",
        )
        ticket = {"ticket_id": f"T-{int(counter['Attributes']['n'])}", **fields}
        table = self.table.name
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": table,
                            "Item": {
                                "pk": "IDEMPOTENCY",
                                "sk": key,
                                "fingerprint": fingerprint,
                                "ticket_id": ticket["ticket_id"],
                            },
                            "ConditionExpression": "attribute_not_exists(pk)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": table,
                            "Item": {"pk": "TICKET", "sk": ticket["ticket_id"], "rec": _to_dynamo(ticket)},
                            "ConditionExpression": "attribute_not_exists(pk)",
                        }
                    },
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            # Another request with the same key won the race; return what it created.
            existing = self._existing(key, fingerprint)
            if existing is None:
                raise
            return existing
        return TicketResult(ticket, created=True)

    # ---- pipeline load -----------------------------------------------------

    def put_new(self, kind: str, item_id: str, rec: dict[str, Any]) -> bool:
        try:
            self.table.put_item(
                Item={"pk": kind, "sk": item_id, "rec": _to_dynamo(rec)},
                ConditionExpression="attribute_not_exists(pk)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def raise_ticket_counter(self, highest: int) -> None:
        try:
            self.table.update_item(
                Key={"pk": "COUNTER", "sk": "TICKET"},
                UpdateExpression="SET n = :h",
                ConditionExpression="attribute_not_exists(n) OR n < :h",
                ExpressionAttributeValues={":h": highest},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    # ---- seeding -----------------------------------------------------------

    def seed(self, data: dict[str, Any]) -> dict[str, int]:
        """Load the sample data. Reference records are overwritten; tickets created
        through the server are kept, and the ticket counter never moves backwards."""
        counts: dict[str, int] = {}
        with self.table.batch_writer(overwrite_by_pkeys=["pk", "sk"]) as batch:
            for kind, id_field in KINDS.items():
                if kind == "TICKET":
                    continue
                records = data[SAMPLE_KEYS[kind]]
                for rec in records:
                    batch.put_item(Item={"pk": kind, "sk": rec[id_field], "rec": _to_dynamo(rec)})
                counts[kind] = len(records)
        tickets = data[SAMPLE_KEYS["TICKET"]]
        for rec in tickets:
            try:
                self.table.put_item(
                    Item={"pk": "TICKET", "sk": rec["ticket_id"], "rec": _to_dynamo(rec)},
                    ConditionExpression="attribute_not_exists(pk)",
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
        counts["TICKET"] = len(tickets)
        highest = max(int(t["ticket_id"].removeprefix("T-")) for t in tickets)
        try:
            self.table.update_item(
                Key={"pk": "COUNTER", "sk": "TICKET"},
                UpdateExpression="SET n = :h",
                ConditionExpression="attribute_not_exists(n) OR n < :h",
                ExpressionAttributeValues={":h": highest},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        return counts


def main() -> None:
    """Seed a table: python -m harbor_mcp.dynamo <table-name>"""
    import os
    import sys

    from harbor_mcp.store import load_sample

    if len(sys.argv) != 2:
        sys.exit("usage: python -m harbor_mcp.dynamo <table-name>")
    backend = DynamoBackend(sys.argv[1], region_name=os.environ.get("AWS_REGION"))
    print(json.dumps({"seeded": backend.seed(load_sample())}))


if __name__ == "__main__":
    main()
