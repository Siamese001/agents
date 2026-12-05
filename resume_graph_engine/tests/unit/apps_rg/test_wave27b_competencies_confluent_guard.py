"""Wave 27b regression tests blocking quarantined synthetic vendor tokens (Confluent/Kafka) in competencies."""
from __future__ import annotations

from apps_rg.runtime.validators.competencies_x2 import _tool_unsupported


def test_competencies_x2_blocks_confluent_and_kafka_even_when_present_in_support_blob() -> None:
    support_blob = "collaborating with Confluent and Kafka and AWS Kinesis and S3 streaming"
    assert _tool_unsupported("Real-time Confluent streaming and data ingestion", support_blob) == "confluent"
    assert _tool_unsupported("Kafka event-driven streaming pipelines", support_blob) == "kafka"
    assert _tool_unsupported("Real-time AWS Kinesis and S3 streaming ingestion", support_blob) is None
