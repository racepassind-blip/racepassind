from backend.api.organizer import _safe_error_metadata


def test_error_metadata_includes_provider_reason_and_operation():
    class ProviderError(Exception):
        operation_name = "Query"
        response = {
            "Error": {
                "Code": "AccessDeniedException",
                "Message": "not authorized to perform: dynamodb:Query",
            }
        }

    assert _safe_error_metadata(ProviderError()) == {
        "errorType": "ProviderError",
        "errorCode": "AccessDeniedException",
        "reason": "not authorized to perform: dynamodb:Query",
        "operation": "Query",
    }
