import azure.durable_functions as df

import logging
import os
from pipelineUtils.prompts import load_prompts
from pipelineUtils.blob_functions import get_blob_content, write_to_blob
from pipelineUtils.azure_openai import run_prompt
import json

name = "callAoai"
bp = df.Blueprint()


def has_all_required_fields(extracted_fields: dict) -> bool:
    """Check if all required fields have non-null values."""
    required_fields = ["invoice_number", "invoice_date", "amount"]
    for field in required_fields:
        if field not in extracted_fields:
            return False
        if extracted_fields[field].get("value") is None:
            return False
    return True


@bp.function_name(name)
@bp.activity_trigger(input_name="inputData")
def run(inputData: dict):
    """
    Processes document extraction results. Uses Document Intelligence confidence scores
    directly when available for deterministic results.
    
    Args:
        inputData: Dict containing text_result (either string or dict with extracted_fields) and instance_id
    
    Returns:
        str: JSON string with extracted fields and confidence scores
    """
    try:
      text_result = inputData.get('text_result')
      instance_id = inputData.get('instance_id')
      
      # Check if we have pre-extracted fields from Document Intelligence
      # These have deterministic confidence scores from OCR
      if isinstance(text_result, dict) and 'extracted_fields' in text_result:
          extracted_fields = text_result['extracted_fields']
          raw_text = text_result.get('raw_text', '')
          
          # Include extracted fields in the prompt so LLM generates accurate summary
          # This ensures the summary reflects what was actually extracted
          extracted_info = "\n\nAlready extracted fields from Document Intelligence:\n"
          extracted_info += json.dumps(extracted_fields, indent=2)
          text_for_llm = raw_text + extracted_info
      else:
          # For non-document inputs (audio, etc.), use text directly
          text_for_llm = text_result
          extracted_fields = None
      
      # Load the prompt and call LLM
      prompt_json = load_prompts()
      full_user_prompt = prompt_json['user_prompt'] + "\n\n" + text_for_llm
      
      logging.info(f"callAoai.py: Full user prompt: {full_user_prompt}")
      response_content = run_prompt(instance_id, prompt_json['system_prompt'], full_user_prompt)
      
      # Strip markdown code block if present
      if response_content:
          response_content = response_content.strip()
          if response_content.startswith('```json'):
              response_content = response_content[7:]  # Remove ```json
          elif response_content.startswith('```'):
              response_content = response_content[3:]  # Remove ```
          if response_content.endswith('```'):
              response_content = response_content[:-3]  # Remove trailing ```
          response_content = response_content.strip()
      else:
          logging.error("LLM returned empty response")
          raise ValueError("LLM returned empty response")
      
      # If we have extracted fields from Document Intelligence, merge them
      # Document Intelligence confidence takes precedence (it's deterministic)
      # Skip Summary - that comes from the LLM, not Document Intelligence
      if extracted_fields and response_content:
          try:
              llm_result = json.loads(response_content)
              for field, data in extracted_fields.items():
                  if field != "Summary" and data.get("value") is not None:
                      # Use Document Intelligence value and confidence (deterministic)
                      llm_result[field] = data
              response_content = json.dumps(llm_result, indent=2)
          except json.JSONDecodeError as e:
              logging.warning(f"Could not parse LLM response as JSON: {e}. Response: {response_content[:200]}")
      
      return response_content
  
    except Exception as e:
        logging.error(f"Error processing Sub Orchestration (callAoai): {instance_id}: {e}")
        raise  # Re-raise to allow Durable Functions to retry