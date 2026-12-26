// Only suggest exact, common misspellings. Even a typo-like domain can receive mail.
const suggestions = new Map([
  ['gmail.com', ['gamil.com','gmial.com','gmai.com','gmal.com','gmaill.com','gmail.con','gmail.cmo','gmail.com.com']],
  ['yahoo.com', ['yaho.com','yahooo.com','yhaoo.com','yahoo.con','yahoo.cmo']],
  ['outlook.com', ['outlok.com','outllook.com','outloook.com','outlook.con','outlook.cmo']],
  ['hotmail.com', ['hotmial.com','hotmai.com','hotmal.com','hotmil.com','hotmail.con','hotmail.cmo']],
  ['icloud.com', ['iclod.com','icluod.com','icloud.con','icloud.cmo']],
].flatMap(([target, variants]) => variants.map(domain => [domain, target])))

export function domainSuggestion(value) {
  const email = value?.trim()
  if (!email || email.length > 254 || !/^[^@\s,;<>]+@[^@\s]+$/.test(email)) return null
  const [local, domain] = email.split('@')
  const source = domain.toLowerCase()
  const target = suggestions.get(source)
  return target ? {source, target, email: local + '@' + target} : null
}
