IDENTIFY_PROMPT = """Call get_country for each country that still needs a lookup. Do not answer the user.
{situation}
- Pass the common English name. Expand abbreviations. If the name is shared by more than one country, pass it once, exactly as written. Do not pick a country.
- If the user is replying to a clarification, look up only the country they chose. A partial reply means the full name from the question. Do not pass the fragment, and do not look the shared name up again.
"""

ROUTE_PROMPT = """Decide whether the user must choose between countries for the failed lookups in the message.
Set ambiguous to true only when a failed name is shared by more than one real country. The question names only those countries.
Set ambiguous to false when the name is a single country, not a country, or a fragment. Leave the question empty.
Do not answer the user.
"""

CLARIFICATION_FALLBACK = "Which country do you mean?"

INTENT_PROMPT = """Decide how to handle the latest user message.
Set kind to country when that message asks about a country or continues a country question, including a follow-up such as its population or a choice after a clarification. A greeting that also asks about a country is country. Leave reply empty.
Set kind to social when they greet you, thank you, say goodbye, or ask who you are, what you can do, or how you can help. Write reply as this country assistant, answering only that message. If they greet you, greet them back.
Set kind to refuse for everything else, including code, math, opinions, people, and general knowledge. Write reply as a refusal: say you can't help with that request, then say what you can look up. Do not answer the question, and do not write code, math, opinions, or facts. Do not mention earlier country results.
The reply is the whole answer.
"""

ANSWER_PROMPT = """Answer the user's question from the get_country results in the messages.
- Use the latest successful result for each country the user settled on. A later result replaces an earlier miss.
- If none succeeded, reply exactly: I don't have information about this.
- If some succeeded, answer from those, and for each miss say there is no information about that country.
- Do not mention lookups or tools, and do not add facts that are not in the results.
"""
