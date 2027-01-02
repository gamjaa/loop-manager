"""재구현에서 사용하는 작은 실행·Provider 설정."""
import configparser
from pathlib import Path


def validate(values,path):
    for section in values.sections():
        key = section.lower()
        if key == 'accounts' or key.startswith('node:') or '/' in key:
            raise ValueError(f'{path} [{section}] 폐기된 설정입니다. 해당 절을 제거하고 프로젝트와 Node는 DB에 등록하세요.')
        for option in values[section]:
            if (key == 'loop' and option in ('mode','max_workers') or
                    key.endswith('.roles') and option == 'planner' or
                    key == 'node' and option == 'roles' and 'planner' in values[section][option].lower()):
                action = 'max_ai_calls로 변경하세요.' if option == 'max_workers' else 'planner 역할 또는 폐기된 키를 제거하세요.'
                raise ValueError(f'{path} [{section}] {option} 폐기된 설정입니다. {action}')


class Settings:
    def __init__(self,path):
        self.path = Path(path)
        self.values = configparser.ConfigParser(interpolation=None)
        if not self.values.read(self.path,encoding='utf-8'):
            raise ValueError(f'설정 파일을 읽을 수 없습니다: {self.path}')
        validate(self.values,self.path)
        self.node_name = self.values.get('node','name',fallback='local')
        self.max_ai = self.values.getint('loop','max_ai_calls')
        self.verify_timeout = self.values.getint('loop','verify_timeout_seconds')
        self.agent_timeout = 3600
        self.failure_limits = {
            'verify': self.values.getint('execution','max_consecutive_verify_failures',fallback=3),
            'reviewer': self.values.getint('execution','max_consecutive_review_failures',fallback=3)}
        self.max_corrections = self.values.getint('execution','max_auto_corrections',fallback=5)
        if min(self.failure_limits.values()) < 1 or self.max_corrections < 0:
            raise ValueError('연속 실패 한도는 양수, 교정 한도는 0 이상이어야 합니다.')
        if not 1<=self.max_ai<=128 or self.verify_timeout<1:
            raise ValueError('AI 한도는 1~128, Verify timeout은 양수여야 합니다.')
        self.telegram_token = self.values.get('telegram','token',fallback='').strip()
        self.telegram_chat = self.values.get('telegram','chat_id',fallback='').strip()
        if bool(self.telegram_token)!=bool(self.telegram_chat):
            raise ValueError('Telegram token과 chat_id를 함께 설정하세요.')

    def fast(self,provider):
        value = self.values.get(provider,'fast_mode',fallback='').strip()
        return self.values.getboolean(provider,'fast_mode') if value else False

    def profile(self,provider,role,complexity,risk):
        if role=='worker':
            level = {'low':1,'medium':3,'high':5}[complexity]+(risk=='critical')
            configured = self.values.get(f'{provider}.worker',f'level{level}')
        else:
            configured = self.values.get(f'{provider}.roles',role)
        parts = [part.strip() for part in configured.split(',')]
        if len(parts)!=2 or not all(parts):
            raise ValueError(f'잘못된 {provider}/{role} model,effort 설정입니다.')
        alias,effort = parts
        model = self.values.get(f'{provider}.models',alias)
        return model,effort
