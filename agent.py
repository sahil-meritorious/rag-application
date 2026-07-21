import os
from typing import List, Dict, Any, Optional
from langchain_groq import ChatGroq
from langchain_core.tools import tool
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage, ToolMessage, BaseMessage
from langchain.agents import create_agent
import requests
from dotenv import load_dotenv
import json

load_dotenv()  # Load environment variables from .env file

# Initialize the language model
# Using Groq directly with ChatGroq
llm = ChatGroq(
    model="qwen/qwen3.6-27b",
    api_key=os.getenv("GROQ_API_KEY"),
    temperature=0.1
)

# Vision-capable model, used only when the user attaches an image. qwen3-32b
# is text-only, so image turns are routed to a multimodal Groq model instead.
vision_llm = ChatGroq(
    model="meta-llama/llama-4-scout-17b-16e-instruct",
    api_key=os.getenv("GROQ_API_KEY"),
    temperature=0.1
)

# Define the tools

@tool
def web_search(query: str) -> str:
    """Search the web for recent or factual information.
    Use this tool for:
    - Current events
    - Weather
    - Latest news
    - Sports
    - Recent facts
    - Internet lookups

    Returns search results with citations.
    """
    import os
    from tavily import TavilyClient
    client = TavilyClient(api_key=os.getenv("TAVILY_API_KEY"))

    response = client.search(
        query=query,
        include_answer=True,
        search_depth="advanced",
        max_results=5
    )

    result = ""
    if response.get('answer'):
        result += f"Answer: {response['answer']}\n\n"

    if response.get('results'):
        result += "Search results:\n"
        for i, result_item in enumerate(response['results'], 1):
            result += f"{i}. {result_item['title']} ({result_item['url']})\n"
            result += f" {result_item['content']}\n\n"

    return result

@tool
def calculate(expression: str) -> str:
    """Evaluate mathematical expressions.
    Use this tool only when calculations are required.

    Examples:
    - 25 * 17
    - (120 + 45) / 3
    - Percentage calculations

    The expression should be a valid mathematical expression that Python can evaluate.
    """
    try:
        # Clean the expression
        # Remove any non-mathematical characters except basic operators and numbers
        allowed_chars = set("0123456789+-*/().% ")
        cleaned_expression = "".join(c for c in expression if c in allowed_chars)

        # Evaluate the expression
        result = eval(cleaned_expression)

        # Format the result
        if isinstance(result, float):
            # Round to avoid floating point precision issues
            if result.is_integer():
                result = int(result)
            else:
                result = round(result, 6)

        return str(result)
    except Exception as e:
        return f"Error evaluating expression: {str(e)}"

@tool
def currency_converter(amount: float, from_currency: str, to_currency: str) -> str:
    """Convert currencies.
    Use this tool to convert between different currencies.

    Examples:
    - Convert 100 USD to INR
    - Convert 50 EUR to GBP

    Parameters:
    - amount: The amount to convert
    - from_currency: The currency to convert from (e.g., USD, EUR, GBP, INR)
    - to_currency: The currency to convert to (e.g., USD, EUR, GBP, INR)

    Returns the converted amount with the target currency symbol.
    """
    try:
        # Simple currency conversion using a free API
        # In a real application, you'd use a more reliable service
        url = f"https://api.exchangerate-api.com/v4/latest/{from_currency.upper()}"
        response = requests.get(url)
        response.raise_for_status()
        data = response.json()

        if to_currency.upper() not in data['rates']:
            return f"Error: Currency {to_currency.upper()} not supported"

        rate = data['rates'][to_currency.upper()]
        converted_amount = amount * rate

        # Format the result
        return f"{amount} {from_currency.upper()} = {converted_amount:.2f} {to_currency.upper()}"
    except Exception as e:
        return f"Error performing currency conversion: {str(e)}"

@tool
def document_search(query: str) -> str:
    """Search internal company knowledge or documents.
    Use this tool only for questions related to company policies, PDFs, manuals, or internal documentation.

    This is a placeholder implementation - in a real application,
    this would connect to a company's internal document database or knowledge base.
    """

    # This is a placeholder implementation. In a real application,
    # this would connect to a company's internal document database or knowledge base.
    # For now, we'll return a generic response.

    # Check for common phrases related to company policies
    policy_keywords = ["leave policy", "vacation policy", "sick leave", "time off", "hr policy", "employee policy", "company policy"]

    if any(keyword in query.lower() for keyword in policy_keywords):
        return "According to our company policy, employees are entitled to 15 paid vacation days per year, 10 paid sick days per year, and 5 paid personal days per year. All leave requests must be submitted at least one week in advance. For extended leave, please contact HR directly."
    else:
        return "No relevant company documents found for this query. Please try rephrasing your question about company policies or internal documentation."

# Define the system prompt
SYSTEM_PROMPT = """You are an AI assistant that can use tools to answer questions.

Follow these instructions carefully:

1. Think carefully before calling any tool.

2. Only call tools when necessary - never call all tools by default.
3. Use the minimum number of tools needed to answer the question.
4. Wait for the result of each tool before deciding your next step.
5. Use the output from previous tool calls as context for subsequent reasoning.
6. Produce a final answer only after all required information has been gathered.
7. Do not make up information that you don't know.
8. Always provide citations when using external information.
9. If you're unsure about an answer, say so.

You have access to these tools:
- web_search(query): Search the web for recent or factual information.
- calculate(expression): Evaluate mathematical expressions.
- currency_converter(amount, from_currency, to_currency): Convert between currencies.
- document_search(query): Search internal company knowledge or documents.

When using tools, be specific about what you're trying to accomplish with each call."""

# Create the agent using create_agent
agent = create_agent(
    model=llm,
    tools=[web_search, calculate, currency_converter, document_search],
    system_prompt=SYSTEM_PROMPT
)


class LangChainAgent:
    """Stateless wrapper around the LangChain agent.

    Conversation continuity across multiple questions in the same chat is
    the caller's responsibility: pass in the prior turns as `history` (built
    from the database for the given chat_id) rather than relying on any
    memory held on this object. Holding history on the instance would leak
    one user's conversation into another's, since a single instance is
    shared by every request.
    """

    def invoke(
        self,
        query: str,
        history: Optional[List[BaseMessage]] = None,
        image_data_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Invoke the LangChain agent with a user query and optional prior turns.
        Returns a dictionary with the final answer and list of tool calls made.
        """
        history = history or []
        try:
            if image_data_url:
                # Tool-calling agent's model has no vision support, so image
                # turns are answered directly by a multimodal model instead.
                messages: List[BaseMessage] = [SystemMessage(content=SYSTEM_PROMPT)]
                messages.extend(history)
                messages.append(
                    HumanMessage(
                        content=[
                            {"type": "text", "text": query},
                            {"type": "image_url", "image_url": {"url": image_data_url}},
                        ]
                    )
                )
                response = vision_llm.invoke(messages)
                return {"answer": response.content, "tool_calls": []}

            messages = list(history)
            messages.append(HumanMessage(content=query))

            # Execute agent
            result = agent.invoke({"messages": messages})

            # Extract the response
            answer = ""
            tool_calls = []

            # Extract the final answer from the last message
            if result["messages"]:
                final_message = result["messages"][-1]
                if isinstance(final_message, AIMessage):
                    answer = final_message.content

            # Extract tool calls from intermediate messages
            for msg in result["messages"]:
                if isinstance(msg, AIMessage):
                    # Handle Groq's format where tool_calls are in additional_kwargs
                    if "tool_calls" in msg.additional_kwargs:
                        for tool_call in msg.additional_kwargs["tool_calls"]:
                            # Find the corresponding tool response
                            tool_response = None
                            for next_msg in result["messages"]:
                                if (isinstance(next_msg, ToolMessage) and
                                    next_msg.tool_call_id == tool_call["id"]):
                                    tool_response = next_msg.content
                                    break

                            tool_calls.append({
                                "tool_name": tool_call["function"]["name"],
                                "tool_input": json.loads(tool_call["function"]["arguments"]),
                                "tool_output": str(tool_response) if tool_response else ""
                            })
                    # Also handle standard LangChain format
                    elif msg.tool_calls:
                        for tool_call in msg.tool_calls:
                            # Find the corresponding tool response
                            tool_response = None
                            for next_msg in result["messages"]:
                                if (isinstance(next_msg, ToolMessage) and
                                    next_msg.tool_call_id == tool_call["id"]):
                                    tool_response = next_msg.content
                                    break

                            tool_calls.append({
                                "tool_name": tool_call["name"],
                                "tool_input": tool_call["args"],
                                "tool_output": str(tool_response) if tool_response else ""
                            })

            return {"answer": answer, "tool_calls": tool_calls}

        except Exception as e:
            return {"answer": f"Error processing request: {str(e)}", "tool_calls": []}
