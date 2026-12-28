function tokenize(value) {
  const text = String(value || '').toLowerCase();
  return [...(text.match(/[a-z][a-z0-9-]{2,}/g) || []), ...(text.match(/[\u3400-\u9fff]{2,}/g) || [])];
}

function routeRequest(input, candidates, availability = []) {
  const request = String(input || '').toLowerCase();
  const words = new Set(tokenize(request));
  const states = new Map(availability.map((entry) => [entry.name, entry]));
  return (candidates || [])
    .map((candidate) => {
      const triggers = candidate.triggers || candidate.skill?.definition?.triggers || [];
      const matchedTriggers = triggers.filter((trigger) => {
        if (typeof trigger !== 'string' || !trigger.trim()) return false;
        try {
          return new RegExp(trigger, 'i').test(request);
        } catch {
          return request.includes(trigger.toLowerCase());
        }
      });
      const terms = new Set(tokenize(`${candidate.name} ${candidate.description || ''}`));
      const matchedTerms = [...terms].filter((term) => words.has(term));
      const readiness = states.get(candidate.name) || null;
      return {
        name: candidate.name,
        score: matchedTriggers.length * 10 + matchedTerms.length,
        matchedTriggers,
        matchedTerms,
        status: readiness?.status || 'unknown',
        available: readiness?.available === true,
        missingBindings: readiness?.missingBindings || [],
        hint: readiness?.hint || null
      };
    })
    .filter((entry) => entry.score > 0)
    .sort((a, b) => b.score - a.score || a.name.localeCompare(b.name));
}

module.exports = { routeRequest };
