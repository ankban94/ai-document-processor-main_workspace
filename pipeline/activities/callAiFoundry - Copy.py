import azure.durable_functions as df

import logging
import os
from pipelineUtils.prompts import load_prompts
from pipelineUtils.blob_functions import get_blob_content, write_to_blob
from pipelineUtils.azure_openai import run_prompt
import json

name = "callAoai"
bp = df.Blueprint()


@bp.function_name(name)
@bp.activity_trigger(input_name="inputData")
def run(inputData: dict):
    """
    Processes document extraction results. Uses Document Intelligence confidence scores
    directly when available for deterministic results, but always calls LLM for summary.
    
    Args:
        inputData: Dict containing text_result (either string or dict with extracted_fields) and instance_id
    
    Returns:
        str: JSON string with extracted fields, confidence scores, and summary
    """
    try:
      text_result = inputData.get('text_result')
      instance_id = inputData.get('instance_id')
      
      # Check if we have pre-extracted fields from Document Intelligence
      # These have deterministic confidence scores from OCR
      if isinstance(text_result, dict) and 'extracted_fields' in text_result:
          extracted_fields = text_result['extracted_fields']
          raw_text = text_result.get('raw_text', '')
          text_for_llm = raw_text
      else:
          # For non-document inputs (audio, etc.), use text directly
          text_for_llm = text_result
          extracted_fields = None
      
      # Always call LLM to generate summary (and fill missing fields if needed)
      prompt_json = load_prompts()
      full_user_prompt = prompt_json['user_prompt'] + "\n\n" + text_for_llm
      
      logging.info(f"callAoai.py: Full user prompt: {full_user_prompt}")
      response_content = run_prompt(instance_id, prompt_json['system_prompt'], full_user_prompt)
      
      if response_content.startswith('```json') and response_content.endswith('```'):
        response_content = response_content.strip('`')
        response_content = response_content.replace('json', '', 1).strip()
      
      # Merge Document Intelligence fields with LLM response
      # Document Intelligence confidence takes precedence (it's deterministic)
      # LLM provides the summary
      if extracted_fields:
          try:
              llm_result = json.loads(response_content)
              for field, data in extracted_fields.items():
                  if data.get("value") is not None:
                      # Use Document Intelligence value and confidence (deterministic)
                      llm_result[field] = data
              response_content = json.dumps(llm_result, indent=2)
          except json.JSONDecodeError:
              logging.warning("Could not parse LLM response as JSON, using as-is")
      
      return response_content
  
    except Exception as e:
        logging.error(f"Error processing Sub Orchestration (callAoai): {instance_id}: {e}")
        raise  # Re-raise to allow Durable Functions to retry