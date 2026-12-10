IDENTIFY_PROMPT = """Call get_country once for each place the user named.

Pass each name through unchanged. Do not expand, narrow, or add names.
After a clarification, look up only the clarified name.
Skip names that already returned found: false.
Do not answer. Write one sentence on what the user wants.
"""

ROUTE_PROMPT = """These lookups found no country:
{missing}

Set ambiguous to true only when a missing name can mean more than one real country.
Then ask which one, naming the possible countries.
Otherwise set ambiguous to false and leave the question empty.
Do not answer the question.
"""

ROUTE_HUMAN_PROMPT = "Should the user clarify these names?"

CLARIFICATION_FALLBACK = "Which country do you mean?"

ANSWER_PROMPT = """Answer from the country lookup results in the conversation.

Use the latest successful result for each country. You may compare values in those results.
If a requested country was not found, reply exactly: I don't have information about this.
Do not mention lookups or add facts that are not in the results.
"""
