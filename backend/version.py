# -*- coding: utf-8 -*-
"""backend.version · 应用版本单一事实源。

FastAPI 实例、/api/health 与 HealthOut 默认值统一引用本常量，
杜绝散落硬编码漂移。发版时与 docker-compose.yml / deploy/install.sh / frontend/package.json 同步更新。
"""
APP_VERSION = '1.0.2'
