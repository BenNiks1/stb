from decouple import config
charset = 'utf8mb4'

TOKEN=config('TOKEN')
AUTH_MSG=config('AUTHMSG')
OPENAI_API_KEY=config('OPENAI_API_KEY')
# Multimodal model for vision (override via .env): e.g. gpt-4o, gpt-4o-mini
OPENAI_VISION_MODEL = config('OPENAI_VISION_MODEL', default='gpt-4o')