import re
from typing import Dict, Optional

def extract_contact_info(text: str) -> Dict[str, Optional[str]]:
    email_pattern = r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b'
    emails = re.findall(email_pattern, text)
    email = emails[0] if emails else None
    
    phone_patterns = [
        r'\+?\d{1,3}[-.\s]?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}',
        r'\+?\d{10,15}',
        r'\d{3}[-.\s]\d{3}[-.\s]\d{4}'
    ]
    phone = None
    for pattern in phone_patterns:
        phones = re.findall(pattern, text)
        if phones:
            phone = phones[0]
            break
    
    linkedin_pattern = r'linkedin\.com/in/[\w-]+'
    linkedins = re.findall(linkedin_pattern, text, re.IGNORECASE)
    linkedin = f"<https://{linkedins>[0]}" if linkedins else None
    
    github_pattern = r'github\.com/[\w-]+'
    githubs = re.findall(github_pattern, text, re.IGNORECASE)
    github = f"<https://{githubs>[0]}" if githubs else None
    
    lines = text.split('\n')[:5]
    name = None
    for line in lines:
        line = line.strip()
        words = line.split()
        if 2 <= len(words) <= 4 and not any(char.isdigit() for char in line):
            if not any(keyword in line.lower() for keyword in ['resume', 'cv', 'curriculum', 'experience', 'education']):
                name = line
                break
    
    return {"email": email, "phone": phone, "linkedin": linkedin, "github": github, "name": name}
