import os
import time
import requests
import threading
import logging
import datetime
import json
from flask import Flask, render_template, jsonify, request
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

app = Flask(__name__)

# Configuração do logger
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


GITHUB_CONFIG_URL = os.environ.get(
    'GITHUB_CONFIG_URL',
    'https://raw.githubusercontent.com/alc0hen/public_lists/refs/heads/main/keep_alive_service.json'
)

# Intervalo para recarregar a configuração do GitHub (em segundos)
CONFIG_REFRESH_INTERVAL = 300  # 5 minutos
# ================================================================

# Armazenamento dinâmico e thread-safe para os sites
monitored_sites = []
sites_lock = threading.Lock()

# Configurações do sistema
system_settings = {
    "min_interval": 30,
    "max_interval": 3600,
    "default_interval": 120,
    "config_refresh_interval": 300
}

# Armazenar histórico de requisições
request_history = []
MAX_HISTORY_SIZE = 100

# Controle de threads
active_threads = {}
threads_lock = threading.Lock()


def add_to_history(url, status, message_type="info"):
    """Adiciona um evento ao histórico de requisições."""
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    request_history.append({
        "timestamp": timestamp,
        "url": url,
        "status": status,
        "type": message_type
    })

    if len(request_history) > MAX_HISTORY_SIZE:
        request_history.pop(0)


def configure_retry_strategy():
    """Configuração de estratégia de retry robusta."""
    return Retry(
        total=3,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        backoff_factor=1
    )


def simulate_browser_headers():
    """Simula headers de um navegador real para evitar bloqueios."""
    return {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8',
        'Accept-Language': 'pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7',
        'DNT': '1',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1'
    }


def make_request(url):
    """Realiza requisição com tratamento de erro e retry."""
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=configure_retry_strategy())
    session.mount('http://', adapter)
    session.mount('https://', adapter)

    try:
        response = session.get(url, headers=simulate_browser_headers(), timeout=10, allow_redirects=True)

        if response.status_code == 200:
            logger.info(f"Requisição bem-sucedida para {url}: {response.status_code}")
            add_to_history(url, f"Sucesso ({response.status_code})", "success")
        else:
            logger.warning(f"Requisição não bem-sucedida para {url}: {response.status_code}")
            add_to_history(url, f"Falha ({response.status_code})", "error")

        return response.status_code

    except requests.exceptions.RequestException as e:
        error_msg = str(e)
        logger.error(f"Erro na requisição para {url}: {error_msg}")
        add_to_history(url, f"Erro: {error_msg[:50]}...", "error")
        return None


def periodic_request(url, interval, stop_event):
    while not stop_event.is_set():
        logger.info(f"Monitorando {url}")
        make_request(url)
        logger.info(f"Monitoramento de {url} completo. Aguardando {interval} segundos.")
        stop_event.wait(interval)


def load_config_from_github():
    try:
        logger.info(f"Carregando configuração do GitHub: {GITHUB_CONFIG_URL}")
        response = requests.get(GITHUB_CONFIG_URL, timeout=10)
        response.raise_for_status()

        config = response.json()
        logger.info(f"Configuração carregada com sucesso. Versão: {config.get('version', 'N/A')}")

        if 'settings' in config:
            system_settings.update(config['settings'])

        return config.get('domains', [])

    except requests.exceptions.RequestException as e:
        logger.error(f"Erro ao carregar configuração do GitHub: {e}")
        add_to_history("GitHub Config", f"Erro ao carregar: {str(e)[:50]}...", "error")
        return []
    except json.JSONDecodeError as e:
        logger.error(f"Erro ao decodificar JSON do GitHub: {e}")
        add_to_history("GitHub Config", "Erro: JSON inválido", "error")
        return []


def stop_all_monitoring_threads():
    """Para todas as threads de monitoramento ativas."""
    with threads_lock:
        for url, thread_info in active_threads.items():
            logger.info(f"Parando thread de monitoramento para {url}")
            thread_info['stop_event'].set()
        active_threads.clear()


def start_monitoring_thread(url, interval):
    """Inicia uma thread de monitoramento para um URL específico."""
    with threads_lock:
        # Se já existe uma thread para este URL, para ela primeiro
        if url in active_threads:
            logger.info(f"Thread já existe para {url}, reiniciando...")
            active_threads[url]['stop_event'].set()

        # Cria novo stop_event e thread
        stop_event = threading.Event()
        thread = threading.Thread(
            target=periodic_request,
            args=(url, interval, stop_event),
            daemon=True
        )

        active_threads[url] = {
            'thread': thread,
            'stop_event': stop_event,
            'interval': interval
        }

        thread.start()
        logger.info(f"Thread de monitoramento iniciada para {url} (intervalo: {interval}s)")


def update_monitored_sites_from_github():
    domains = load_config_from_github()

    if not domains:
        logger.warning("Nenhum domínio carregado do GitHub. Mantendo configuração atual.")
        return

    with sites_lock:
        # Para todas as threads existentes
        stop_all_monitoring_threads()

        # Limpa a lista atual
        monitored_sites.clear()

        # Adiciona novos sites e inicia monitoramento
        ignored_count = 0
        for domain in domains:
            url = domain.get('url')
            interval = domain.get('interval', system_settings['default_interval'])
            description = domain.get('description', '')
            stts = str(domain.get('stts', '')).strip().lower()

            if stts == 'pass':
                ignored_count += 1
                logger.info(f"Site ignorado (stts=pass): {url} - {description}")
                continue

            if url:
                site_info = {
                    "url": url,
                    "interval": interval,
                    "description": description
                }
                monitored_sites.append(site_info)
                start_monitoring_thread(url, interval)
                logger.info(f"Site adicionado: {url} (intervalo: {interval}s) - {description}")

        history_msg = f"{len(monitored_sites)} sites carregados do GitHub"
        if ignored_count:
            history_msg += f" ({ignored_count} ignorado{'s' if ignored_count > 1 else ''} por stts=pass)"
        add_to_history("Sistema", history_msg, "info")


def config_refresh_loop():
    """Loop que atualiza periodicamente a configuração do GitHub."""
    while True:
        time.sleep(system_settings.get('config_refresh_interval', CONFIG_REFRESH_INTERVAL))
        logger.info("Atualizando configuração do GitHub...")
        update_monitored_sites_from_github()


@app.route('/')
def home():
    """Rota inicial para exibir a interface do usuário."""
    logger.info("Requisição recebida na rota principal")
    return render_template('index.html')


@app.route('/api/logs')
def get_logs():
    """API para obter logs em tempo real."""
    return jsonify(request_history)


@app.route('/api/status')
def get_status():
    """API para obter status do serviço."""
    with sites_lock:
        current_sites = list(monitored_sites)

    status = {
        "status": "online",
        "uptime": get_uptime(),
        "monitored_sites": current_sites,
        "github_config_url": GITHUB_CONFIG_URL,
        "config_refresh_interval": system_settings.get('config_refresh_interval', CONFIG_REFRESH_INTERVAL)
    }
    return jsonify(status)


@app.route('/api/add_site', methods=['POST'])
def add_site():
    """API para adicionar um novo site para monitoramento (temporário - não persiste no GitHub)."""
    data = request.get_json()
    if not data or 'url' not in data or 'interval' not in data:
        return jsonify({"status": "error", "message": "Dados inválidos."}), 400

    new_url = data['url']
    description = data.get('description', '')

    try:
        new_interval = int(data['interval'])
        min_int = system_settings.get('min_interval', 30)
        max_int = system_settings.get('max_interval', 3600)

        if new_interval < min_int:
            return jsonify({
                "status": "error",
                "message": f"O intervalo deve ser de no mínimo {min_int} segundos."
            }), 400

        if new_interval > max_int:
            return jsonify({
                "status": "error",
                "message": f"O intervalo deve ser de no máximo {max_int} segundos."
            }), 400

    except (ValueError, TypeError):
        return jsonify({"status": "error", "message": "O intervalo deve ser um número inteiro."}), 400

    with sites_lock:
        # Verifica se o site já está sendo monitorado
        if any(site['url'] == new_url for site in monitored_sites):
            return jsonify({"status": "error", "message": "Este site já está sendo monitorado."}), 409

        # Adiciona o novo site à lista
        new_site = {
            "url": new_url,
            "interval": new_interval,
            "description": description,
            "temporary": True  # Marca como temporário (não vem do GitHub)
        }
        monitored_sites.append(new_site)

        # Inicia monitoramento
        start_monitoring_thread(new_url, new_interval)

        logger.info(f"Novo site adicionado (temporário): {new_url} a cada {new_interval}s")
        add_to_history(new_url, "Site adicionado manualmente", "info")

    return jsonify({
        "status": "success",
        "message": f"Site {new_url} adicionado com sucesso. (Nota: Esta adição é temporária e será substituída na próxima atualização do GitHub)"
    })


@app.route('/api/reload_config', methods=['POST'])
def reload_config():
    """API para forçar recarregamento da configuração do GitHub."""
    logger.info("Recarregamento manual da configuração solicitado")
    update_monitored_sites_from_github()
    return jsonify({
        "status": "success",
        "message": "Configuração recarregada do GitHub"
    })


def get_uptime():
    """Retorna o tempo de atividade do serviço."""
    delta = datetime.datetime.now() - start_time
    hours, remainder = divmod(delta.seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{delta.days} dias, {hours} horas, {minutes} minutos"


if __name__ == '__main__':
    logger.info("=" * 60)
    logger.info("Iniciando serviço de Keep-Alive")
    logger.info(f"URL de configuração do GitHub: {GITHUB_CONFIG_URL}")
    logger.info("=" * 60)

    start_time = datetime.datetime.now()

    # Carrega configuração inicial do GitHub
    logger.info("Carregando configuração inicial do GitHub...")
    update_monitored_sites_from_github()

    # Inicia thread para atualização periódica da configuração
    config_thread = threading.Thread(target=config_refresh_loop, daemon=True)
    config_thread.start()
    logger.info(
        f"Thread de atualização de configuração iniciada (intervalo: {system_settings.get('config_refresh_interval', CONFIG_REFRESH_INTERVAL)}s)")

    # Inicia servidor Flask
    port = int(os.environ.get('PORT', 10000))
    logger.info(f"Iniciando servidor Flask na porta {port}")
    app.run(host='0.0.0.0', port=port)