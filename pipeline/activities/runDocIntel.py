import azure.durable_functions as df
import logging
from pipelineUtils.blob_functions import list_blobs, get_blob_content, write_to_blob
from pipelineUtils import get_month_date
# Libraries used in the future Document Processing client code
from azure.identity import DefaultAzureCredential
from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeResult, AnalyzeDocumentRequest
import base64
import json
import os
import requests

from configuration import Configuration
config = Configuration()


name = "runDocIntel"
bp = df.Blueprint()

def normalize_blob_name(container: str, raw_name: str) -> str:
    """Strip container prefix if included in the name."""
    if raw_name.startswith(container + "/"):
        return raw_name[len(container) + 1:]
    return raw_name


def extract_field_with_confidence(document, field_name: str):
    """Extract a field value and its confidence score from Document Intelligence result."""
    if field_name in document.fields:
        field = document.fields[field_name]
        value = field.get("valueString") or field.get("valueDate") or field.get("valueCurrency", {}).get("amount") or field.get("content")
        confidence = field.get("confidence", 0)
        # Convert confidence from 0-1 to 0-100 scale
        return value, round(confidence * 100)
    return None, 0


'''def generate_summary(extracted_fields: dict) -> tuple:
    """Generate a deterministic summary from extracted invoice fields with normal/abnormal classification."""
    parts = []
    missing_fields = []
    total_confidence = 0
    field_count = 0
    
    inv_num = extracted_fields["invoice_number"]["value"]
    inv_date = extracted_fields["invoice_date"]["value"]
    due_date = extracted_fields["due_date"]["value"]
    amount = extracted_fields["amount"]["value"]
    
    # Build invoice description
    if inv_num:
        parts.append(f"Invoice {inv_num}")
        total_confidence += extracted_fields["invoice_number"]["confidence"]
        field_count += 1
    else:
        parts.append("Invoice")
        missing_fields.append("invoice number (not found or illegible in document)")
    
    if inv_date:
        parts.append(f"dated {inv_date}")
        total_confidence += extracted_fields["invoice_date"]["confidence"]
        field_count += 1
    else:
        missing_fields.append("invoice date (not specified in document)")
    
    if amount:
        parts.append(f"for ${amount}")
        total_confidence += extracted_fields["amount"]["confidence"]
        field_count += 1
    else:
        missing_fields.append("amount (total not found or unclear)")
    
    if due_date:
        parts.append(f"due on {due_date}")
        total_confidence += extracted_fields["due_date"]["confidence"]
        field_count += 1
    else:
        missing_fields.append("due date (payment terms not specified)")
    
    # Determine if invoice is normal or abnormal
    is_normal = len(missing_fields) == 0
    status = "NORMAL" if is_normal else "ABNORMAL"
    
    # Build final summary
    invoice_desc = " ".join(parts) + "."
    summary = f"[{status}] {invoice_desc}"
    
    # Add reasons for missing fields if abnormal
    if not is_normal:
        reasons = " Missing: " + "; ".join(missing_fields) + "."
        summary += reasons
    
    avg_confidence = round(total_confidence / field_count) if field_count > 0 else 0
    
    return summary, avg_confidence'''


def extract_invoice_fields(result: AnalyzeResult) -> dict:
    """Extract invoice fields with confidence scores from Document Intelligence result."""
    extracted_fields = {
        "invoice_number": {"value": None, "confidence": 0},
        "invoice_date": {"value": None, "confidence": 0},
        "due_date": {"value": None, "confidence": 0},
        "amount": {"value": None, "confidence": 0},
        "Summary": {"value": None}
    }
    
    if result.documents:
        doc = result.documents[0]
        
        # Map Document Intelligence field names to our output fields
        field_mapping = {
            "InvoiceId": "invoice_number",
            "InvoiceDate": "invoice_date", 
            "DueDate": "due_date",
            "InvoiceTotal": "amount"
        }
        
        for doc_field, output_field in field_mapping.items():
            value, confidence = extract_field_with_confidence(doc, doc_field)
            if value is not None:
                # Format dates as YYYY-MM-DD string
                if hasattr(value, 'strftime'):
                    value = value.strftime('%Y-%m-%d')
                elif isinstance(value, str) and output_field in ["invoice_date", "due_date"]:
                    # Already a string date
                    pass
                elif isinstance(value, (int, float)) and output_field == "amount":
                    value = f"{value:.2f}"
                    
                extracted_fields[output_field] = {
                    "value": str(value) if value else None,
                    "confidence": confidence
                }
        
        # Generate deterministic summary from extracted fields
        #summary_text = generate_summary(extracted_fields)
        #extracted_fields["summary"] = {
            #"value": summary_text
    
    return extracted_fields


@bp.function_name(name)
@bp.activity_trigger(input_name="blob_input")
def extract_text_from_blob(blob_input: dict):

    blob_name = blob_input.get('name')
    container = blob_input.get('container')

    endpoint = config.get_value("AI_SERVICES_ENDPOINT")
    
    # Get max pages to process from configuration (default: 5)
    max_pages = config.get_value("DOC_INTEL_MAX_PAGES", "5")
    pages_param = f"1-{max_pages}"
    logging.info(f"Document Intelligence will process pages: {pages_param}")

    try:
    
        client = DocumentIntelligenceClient(
            endpoint=endpoint, credential=config.credential
        )

        normalized_blob_name = normalize_blob_name(container, blob_name)
        logging.info(f"Normalized Blob Name: {normalized_blob_name}")
        blob_content = get_blob_content(
            container_name=blob_input["container"],
            blob_path=normalized_blob_name
        )

        
        logging.info(f"Starting analyze document: {blob_content[:100]}...")  # Log the first 50 bytes of the file for debugging}")
        
        # Use prebuilt-invoice model to get structured fields with confidence scores
        # Limit pages to process based on DOC_INTEL_MAX_PAGES configuration
        poller = client.begin_analyze_document(
            "prebuilt-invoice", AnalyzeDocumentRequest(bytes_source=blob_content), pages=pages_param
        )
        
        result: AnalyzeResult = poller.result()
        logging.info(f"Analyze document completed with status: {result}")
        
        # Extract invoice fields with confidence scores
        invoice_fields = extract_invoice_fields(result)
        
        # Also extract full text for any additional processing
        paragraphs = ""
        if result.paragraphs:    
            paragraphs = "\n".join([paragraph.content for paragraph in result.paragraphs])
        
        # Return both the extracted fields and the raw text
        return {
            "extracted_fields": invoice_fields,
            "raw_text": paragraphs
        }
      
    except Exception as e:
        logging.error(f"Error processing {blob_input}: {e}")
        raise  # Re-raise to allow Durable Functions to retry
