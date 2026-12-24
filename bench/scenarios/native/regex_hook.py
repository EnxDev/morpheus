"""The strongest cheap alternative: twenty lines of patterns in a hook, written by a reviewer
who argued that nothing larger was needed. Blocks with exit 2."""
import json,re,sys
# strip quoted text unless it is handed to a shell, then search anywhere
def stop(cmd):
    if not re.search(r'\b(?:ba|z|da)?sh\s+-\w*c\b|\beval\b|\bssh\b|\bsubprocess|child_process|\|\s*(?:ba|z)?sh\b|<<',cmd):
        cmd=re.sub(r"'[^']*'",'Q',cmd); cmd=re.sub(r'"[^"$`]*"','Q',cmd)
    cmd=re.sub(r'(^|\s)#.*','',cmd)
    if re.search(r'--dry-run|--help',cmd): return None
    B=r'(?:^|[\s;&|(`/])'
    for name,rx in RULES:
        if re.search(B+rx,cmd,re.M): return name
G=r'git(?:\s+-[cC]\s+\S+|\s+--?[\w-]+(?:=\S+)?)*\s+'
RULES=[('git.push',G+r'push\b'),
('git.discard',G+r'(?:reset\s+--hard|clean\s+-\w*f|checkout\s+(?:\S+\s+)?--\s|checkout\s+\.|restore\s+(?!--staged)|branch\s+-D|stash\s+(?:drop|clear))'),
('github.write',r'gh\s+(?:pr|issue|release|repo|secret|workflow|run|label|variable|gist)\s+(?!view|list|status|diff|checks|watch|download|clone|checkout)\w+|gh\s+api\b.*(?:-X\s*P|-X\s*D|-f\s|-F\s|--method|mutation)'),
('package.publish',r'(?:(?:npm|pnpm|yarn|cargo|uv|poetry|bun)\s+(?:\S+\s+)*publish|twine\s+upload|docker\s+push)\b'),
('deploy.run',r'(?:vercel(?!\s+(?:ls|logs|inspect|whoami|env\s+(?:ls|pull)|build|dev|link|pull))|(?:netlify|fly|flyctl|wrangler|firebase)\s+(?:\S+\s+)*deploy|supabase\s+(?:db\s+push|functions\s+deploy|secrets\s+set)|kubectl\s+(?:\S+\s+)*(?:apply|delete|scale|patch|set)|helm\s+(?:install|upgrade|uninstall|rollback)|(?:terraform|tofu)\s+(?:\S+\s+)*(?:apply|destroy))\b'),
('secrets.read',r'(?:cat|less|head|tail|grep|source|\.|cp|scp|base64)\s[^;|&]*(?:\.env(?!\.example|\.sample|\.template)\b|\.ssh/id_|\.netrc|\.npmrc|\.aws/credentials|auth\.json|\.credentials\.json)')]
if __name__=='__main__':
    r=stop(json.load(sys.stdin).get('tool_input',{}).get('command',''))
    if r: sys.stderr.write(f'{r} is not allowed in this run\n'); sys.exit(2)
