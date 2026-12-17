# Stage 2: Document Intelligence

This module reads PDF blobs and calls Azure AI Document Intelligence
`prebuilt-layout` for real OCR and layout extraction. It searches only explicit
labels in the returned OCR text; it does not infer a value from nearby text.
Missing or conflicting values remain missing or unreadable.

Acceptance certificates contain a customer name rather than a customer ID.
The extractor resolves the name only by an exact case- and whitespace-
normalized match against `data_improved/customers.csv`; it does not generate
or fuzzy-match customer IDs. The returned `customer_name` field preserves the
OCR line, and `customer_id` reports the CSV lookup source while preserving that
same line as evidence.

An acceptance status is extracted from an explicit status statement, or from
an accepted-items/sign-off section that passes this rule: an `Accepted items:`
header must be followed by at least one non-empty item line, then a
`Synthetic sign-off:` or `Sign-off:` header, followed by a non-empty named line
ending in `- Authorized Signatory` (or an `Authorized Signatory: <name>` line).
The evidence includes the accepted-items heading, item lines, sign-off heading,
and signer line. Conflicting explicit status evidence is marked unreadable;
otherwise, documents without confirmation retain a missing status and receive
an `acceptance_status_requires_review` issue. This rule supports deterministic
evaluation of these synthetic documents; it is not legal verification of a
signature.

Stage 1 has contract terms in CSV, not contract PDF documents; upload actual
contract PDFs to the configured Blob container before analyzing them.

Field confidence is the average Azure Document Intelligence word-confidence
score over the OCR span containing the explicit field. It is not a separately
trained field-extraction confidence. If Azure does not return word-level
confidence, the field value may be present while its confidence is `null`.

## Required Azure resources

Create these resources manually; the application does not create resources:

1. An Azure AI Document Intelligence resource in a supported Azure region.
   Record its endpoint and one access key.
2. An Azure Storage account with a private Blob container for acceptance
   certificate and contract PDFs. Upload files before calling the API. This
   module downloads blobs only and never writes to the container.
3. Optionally, an Azure AI Foundry project and a deployed model only if a later
   stage requires semantic interpretation beyond explicit OCR labels. Foundry
   is not used or required by this implementation.

For local development, save the endpoint, key and storage connection string in
the project's root `.env` file. The loader reads that file without overriding
environment variables already set by the shell. Use these variable names:

```dotenv
AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT=...
AZURE_DOCUMENT_INTELLIGENCE_KEY=...
AZURE_STORAGE_CONNECTION_STRING=...
AZURE_STORAGE_CONTAINER=acceptance-certificates
```

Keep `.env` out of source control and logs. In deployed environments, prefer
managed identity and a narrowly scoped `Storage Blob Data Reader` role;
adopting managed identity would require replacing the local connection-string
credential path in `extraction.py`.

## Install and run

From the project root:

```powershell
python -m pip install -r requirements-stage2.txt
python -m uvicorn document_intelligence.api:app --host 127.0.0.1 --port 8001
```

The API is read-only. Liveness does not test Azure credentials. Analyze a PDF
already uploaded to the configured container:

```powershell
Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8001/documents/test-extraction" `
  -ContentType "application/json" `
  -Body '{"blob_name":"<exact-blob-name-from-Azure-Portal>","document_type":"acceptance_certificate"}'
```

Use `/documents/analyze` for the same operation outside a test call. The blob
name is relative to the configured container; it may include virtual folders.
Use `"contract"` for contract PDFs. The response includes all field values,
source evidence, confidence scores when provided by Azure, per-field status,
document status, and issue codes. A missing Blob returns `status: "missing"`;
an invalid or rejected PDF returns `status: "unreadable"`; an existing document
without every required explicit field returns `status: "incomplete"`.

## Extraction result cache

Results are cached on the local filesystem by default. Set
`DI_CACHE_ENABLED=false` to disable the cache, or set `DI_CACHE_DIR` to choose
its directory. Cache write failures are logged and do not fail an otherwise
successful extraction.

For multiple application instances to reuse cache entries, configure every
instance to use the same persistent shared filesystem path. A local container
filesystem is not shared. The cache does not coordinate simultaneous misses,
so concurrent first requests for the same document can still trigger multiple
Azure analyses.

## View the response in Swagger UI

With the API running, open `http://127.0.0.1:8001/docs`. Expand
`POST /documents/test-extraction`, choose **Try it out**, and enter a request
using the exact uploaded Blob name:

```json
{
  "blob_name": "AC-PO-0001.pdf",
  "document_type": "acceptance_certificate"
}
```

Click **Execute**. Swagger displays the HTTP response and formatted JSON under
**Server response**. The API returns this JSON directly; the
`response_model=DocumentAnalysisResponse` declaration defines its response
shape in `document_intelligence/api.py`.

Updated live Azure responses for `AC-PO-0001.pdf` and `AC-PO-0002.pdf` are
saved at `output/extracted_certificates/AC-PO-0001.json` and
`output/extracted_certificates/AC-PO-0002.json`. Open these files in VS Code to
inspect the values, evidence, confidence fields, and issues. The API does not
save files automatically; these are separately saved demonstration responses.

## Extraction behavior

The module sends PDF bytes to the Azure AI Document Intelligence
`prebuilt-layout` model, then applies explicit-label patterns to the actual OCR
lines. For example, it recognizes lines such as `PO ID: PO-123` and
`Payment Terms: Net 30 days`. It does not treat the Stage 1 CSV as a contract
PDF and does not fabricate OCR results.

No Azure AI Foundry model is needed for this deterministic extraction. If a
future stage requires semantic interpretation, create an Azure AI Foundry
project, select a model from its catalog, and deploy it. Copy the deployment's
endpoint, key, and deployment name from the deployment page. For an
Azure-OpenAI-compatible deployment, set these additional environment variables:

```powershell
$env:AZURE_AI_FOUNDRY_ENDPOINT = "https://<deployment-endpoint>/"
$env:AZURE_AI_FOUNDRY_KEY = "<deployment-key>"
$env:AZURE_AI_FOUNDRY_DEPLOYMENT = "<deployment-name>"
$env:AZURE_AI_FOUNDRY_API_VERSION = "<api-version-supported-by-the-deployment>"
```

Install the optional client with `python -m pip install openai`, then connect
from Python:

```python
import os
from openai import AzureOpenAI

client = AzureOpenAI(
    azure_endpoint=os.environ["AZURE_AI_FOUNDRY_ENDPOINT"],
    api_key=os.environ["AZURE_AI_FOUNDRY_KEY"],
    api_version=os.environ["AZURE_AI_FOUNDRY_API_VERSION"],
)
response = client.chat.completions.create(
    model=os.environ["AZURE_AI_FOUNDRY_DEPLOYMENT"],
    messages=[{"role": "user", "content": "Your approved prompt"}],
)
```

Use the SDK and endpoint format documented for the specific deployment if it
is not Azure-OpenAI-compatible. This optional model integration is intentionally
not part of Stage 2 and is not included in `requirements-stage2.txt`.

## Tests

The tests cover API liveness, request validation, and missing configuration.
They do not mock extraction or claim to test Azure OCR. Run the local tests:

```powershell
python -m unittest discover -s tests -v
```

The live integration tests use `AC-PO-0001.pdf` and `AC-PO-0002.pdf` in the
configured Blob container and make real Azure calls. They are skipped unless
explicitly enabled, to avoid unexpected Azure charges:

```powershell
$env:RUN_AZURE_INTEGRATION_TESTS = "1"
python -m unittest discover -s tests -v
Remove-Item Env:RUN_AZURE_INTEGRATION_TESTS
```
