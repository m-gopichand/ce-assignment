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

ANSWER_PROMPT = """Answer the user's question from the get_country results in the messages.
- Use the latest successful result for each country the user settled on. A later result replaces an earlier miss.
- If none succeeded, reply exactly: I don't have information about this.
- If some succeeded, answer from those, and for each miss say there is no information about that country.
- Do not mention lookups or tools, and do not add facts that are not in the results.
"""
