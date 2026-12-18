import sys
import os
import re
import time
from datetime import datetime
from getpass import getpass

try:
    from netmiko import ConnectHandler, NetmikoTimeoutException, NetmikoAuthenticationException
except ImportError:
    print("ERRO CRÍTICO: Biblioteca 'netmiko' não instalada.")
    print("Por favor, execute: pip install netmiko")
    sys.exit(1)

# --- CONFIGURAÇÕES GLOBAIS ---
TIMEOUT_COMANDO = 600  # Tempo em segundos que ele espera o roteador responder (10 minutos)
MAX_RETRIES_CONEXAO = 999 # Tenta reconectar praticamente para sempre

# --- CLASSE DE ESTADO ---
class AppState:
    def __init__(self):
        self.ip = ""
        self.username = ""
        self.password = ""
        self.xconnect_group = ""
        self.interface_nova_fisica = ""
        self.last_collection_id = None

    def is_configured(self):
        return all([self.ip, self.username, self.password, self.xconnect_group, self.interface_nova_fisica])

state = AppState()

# --- FUNÇÕES DE UTILIDADE ---
def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

def get_next_short_id():
    """Gera ID sequencial 0001, 0002, etc."""
    files = [f for f in os.listdir('.') if f.endswith('_Group.txt')]
    
    # Filtra apenas arquivos que começam com 4 digitos numéricos
    valid_ids = []
    for f in files:
        prefix = f.split('_')[0]
        if prefix.isdigit() and len(prefix) == 4:
            valid_ids.append(int(prefix))
            
    if not valid_ids:
        return "0001"
    
    next_id = max(valid_ids) + 1
    return f"{next_id:04d}"

def banner_migracao():
    return "\n" + "!" * 60 + "\n! " + "MIGRACAO".center(56) + " !\n" + "!" * 60 + "\n"

def banner_desprov():
    return "\n" + "!" * 60 + "\n! " + "DESPROVISIONAMENTO".center(56) + " !\n" + "!" * 60 + "\n"

# --- FUNÇÕES DE CONEXÃO ---
def criar_conexao():
    """Cria a conexão SSH inicial"""
    device = {
        'device_type': 'cisco_xr',
        'host': state.ip,
        'username': state.username,
        'password': state.password,
        'global_delay_factor': 4, # Aumentado para tolerar lentidão extrema
        'banner_timeout': 60,
        'auth_timeout': 60,
    }
    try:
        print(f"\n[INFO] Conectando a {state.ip}...")
        net_connect = ConnectHandler(**device)
        net_connect.send_command("terminal length 0", read_timeout=30)
        return net_connect
    except Exception as e:
        print(f"[ERRO] Falha ao conectar: {e}")
        return None

def enviar_comando_resiliente(conn_wrapper, comando, descricao):
    """
    Envia comando com loop de reconexão infinito.
    conn_wrapper é uma lista mutável [objeto_conexao] para permitir atualização.
    """
    while True:
        try:
            # Tenta enviar o comando com timeout longo
            output = conn_wrapper[0].send_command(comando, read_timeout=TIMEOUT_COMANDO)
            return output
        except Exception as e:
            print(f"\n[ALERTA] Erro ao processar '{descricao}': {e}")
            print("[ACAO] Tentando recuperar conexão em 5 segundos...")
            time.sleep(5)
            
            # Loop de reconexão
            while True:
                try:
                    # Tenta desconectar o objeto antigo se existir
                    try: conn_wrapper[0].disconnect() 
                    except: pass
                    
                    # Reconecta
                    nova_conn = criar_conexao()
                    if nova_conn:
                        conn_wrapper[0] = nova_conn
                        print("[INFO] Conexão restabelecida! Retomando coleta...")
                        break # Sai do loop de reconexão e volta para tentar o comando
                except Exception as rec_e:
                    print(f".", end="", flush=True) # Loading effect
                    time.sleep(5)

# --- MENU 1: CONFIGURAÇÃO ---
def menu_configuracao():
    while True:
        clear_screen()
        print("=== MENU CONFIGURAÇÃO ===")
        print(f"1. IP: {state.ip}")
        print(f"2. USUARIO: {state.username}")
        print(f"3. SENHA: {'*****' if state.password else ''}")
        print(f"4. XCONNECT GROUP (Alvo): {state.xconnect_group}")
        print(f"5. INTERFACE NOVA (Física): {state.interface_nova_fisica}")
        print("6. VALIDACAO ACESSO (Listar Groups)")
        print("0. VOLTAR")
        
        opt = input("\nOpção: ")
        
        if opt == '1': state.ip = input("Digite o IP: ")
        elif opt == '2': state.username = input("Digite o Usuário: ")
        elif opt == '3': state.password = getpass("Digite a Senha: ")
        elif opt == '4': state.xconnect_group = input("Digite o nome do XConnect Group: ")
        elif opt == '5': state.interface_nova_fisica = input("Digite a Nova Interface Física (ex: TenGigE0/0/0/10): ")
        elif opt == '6': 
            conn = criar_conexao()
            if conn:
                # Usamos o wrapper [conn] para ser compatível com nossa função resiliente, 
                # embora aqui seja um comando simples.
                out = enviar_comando_resiliente([conn], "show l2vpn xconnect groups", "Listar Grupos")
                print("\n=== GRUPOS DISPONÍVEIS ===")
                print(out)
                conn.disconnect()
                input("\nPressione Enter para continuar...")
        elif opt == '0': break

# --- MENU 2: COLETAR ---
def executar_coleta():
    if not state.is_configured():
        print("\nERRO: Configuração incompleta. Preencha todos os campos no Menu 1.")
        input("Pressione Enter...")
        return

    # Estabelece conexão inicial
    net_connect = criar_conexao()
    if not net_connect:
        input("Falha na conexão inicial. Pressione Enter...")
        return

    # Wrapper para permitir troca da conexão dentro das funções
    conn_wrapper = [net_connect]

    try:
        collection_id = get_next_short_id()
        print(f"\n>>> INICIANDO COLETA ID: {collection_id} <<<")
        print(f"Nota: Timeout configurado para {TIMEOUT_COMANDO}s. Se cair, reconecta automático.")

        # 1. Coletar Grupo XConnect
        cmd_group = f"show run l2vpn xconnect group {state.xconnect_group}"
        print(f"\n[PASS 1/2] Coletando Grupo XConnect...")
        
        group_config = enviar_comando_resiliente(conn_wrapper, cmd_group, "Coleta XConnect Group")
        
        file_group = f"{collection_id}_Group.txt"
        with open(file_group, "w", encoding='utf-8') as f:
            f.write(group_config)
        
        # 2. Identificar Interfaces
        interfaces_encontradas = re.findall(r'interface\s+([a-zA-Z0-9/\.]+)', group_config)
        interfaces_uniques = list(dict.fromkeys(interfaces_encontradas))
        total_int = len(interfaces_uniques)
        
        print(f"\n[PASS 2/2] Detectadas {total_int} interfaces para detalhamento.")
        
        all_interfaces_config = ""
        
        # 3. Coletar interfaces uma a uma com resiliência
        for idx, intf in enumerate(interfaces_uniques, 1):
            print(f"Coletando {idx}/{total_int}: {intf}")
            
            cmd_int = f"show run interface {intf}"
            int_cfg = enviar_comando_resiliente(conn_wrapper, cmd_int, f"Interface {intf}")
            
            all_interfaces_config += f"!!START_INT:{intf}\n"
            all_interfaces_config += int_cfg + "\n"
            all_interfaces_config += f"!!END_INT\n"
        
        # Salvar arquivo final
        file_interfaces = f"{collection_id}_Interfaces.txt"
        with open(file_interfaces, "w", encoding='utf-8') as f:
            f.write(all_interfaces_config)
            
        state.last_collection_id = collection_id
        
        print(f"\n" + "="*40)
        print(f"SUCESSO TOTAL! ID: {collection_id}")
        print(f"Arquivos: {file_group} e {file_interfaces}")
        print(f"="*40)
        
        conn_wrapper[0].disconnect()
        input("\nPressione Enter para voltar...")

    except Exception as e:
        print(f"Erro fatal não recuperado: {e}")
        input("Pressione Enter...")

# --- MENU 3: GERAR SCRIPT ---
def gerar_script_migracao():
    files = os.listdir('.')

    ids_group = {
        f.split('_')[0]
        for f in files
        if f.endswith('_Group.txt') and f.split('_')[0].isdigit()
    }

    ids_interfaces = {
        f.split('_')[0]
        for f in files
        if f.endswith('_Interfaces.txt') and f.split('_')[0].isdigit()
    }

    valid_ids = sorted(ids_group.intersection(ids_interfaces))

    if not valid_ids:
        print("[ERRO] Nenhuma coleta válida encontrada.")
        input("Enter...")
        return

    # 1. ESCOLHER O ID DA COLETA
    while True:
        print("\n--- COLETAS DISPONÍVEIS ---")
        print(", ".join(valid_ids))

        target_id = input("Digite o número da coleta que deseja analisar: ").strip()

        if not target_id:
            print("[AVISO] Digite um ID.")
            continue

        if not target_id.isdigit():
            print("[AVISO] O ID deve conter apenas números.")
            continue

        if target_id not in valid_ids:
            print("[AVISO] ID inválido. Escolha um dos IDs disponíveis.")
            continue

        break

    file_group_name = f"{target_id}_Group.txt"
    file_interfaces_name = f"{target_id}_Interfaces.txt"

    # 2. LEITURA E LIMPEZA DE CARACTERES ESPECIAIS
    try:
        with open(file_group_name, 'r', encoding='utf-8') as f:
            content_group = f.read().replace('\r', '')

        with open(file_interfaces_name, 'r', encoding='utf-8') as f:
            content_interfaces = f.read().replace('\r', '')
    except FileNotFoundError:
        print("[ERRO] Arquivos não encontrados.")
        input("Enter...")
        return

    # 3. MAPEAMENTO DE CONFIGS (Subinterface -> Config)
    interface_configs = {}
    raw_ints = content_interfaces.split('!!START_INT:')

    for block in raw_ints:
        if '!!END_INT' in block:
            parts = block.split('\n', 1)
            int_name = parts[0].strip()
            cfg_body = parts[1].split('!!END_INT')[0]
            interface_configs[int_name] = cfg_body

    # 4. IDENTIFICAR INTERFACES FÍSICAS (Tudo antes do ponto)
    sub_matches = re.findall(r'interface\s+([a-zA-Z0-9\-/]+\.\d+)', content_group)
    fisicas_no_arquivo = sorted(list(set([s.split('.')[0] for s in sub_matches])))

    if not fisicas_no_arquivo:
        print("[AVISO] Nenhuma interface física encontrada no arquivo.")
        input("Enter...")
        return

    print("\n--- INTERFACES FÍSICAS DISPONÍVEIS ---")
    for idx, ph in enumerate(fisicas_no_arquivo):
        print(f"{idx + 1}. {ph}")

    while True:
        sel = input("\nSelecione as interfaces (ex: 1,3,5): ").strip()

        if not sel:
            print("[AVISO] Informe pelo menos uma interface.")
            continue

        try:
            selected_indices = [int(x.strip()) for x in sel.split(',') if x.strip().isdigit()]
            selected_physicals = [
                fisicas_no_arquivo[i - 1].strip()
                for i in selected_indices
                if 0 < i <= len(fisicas_no_arquivo)
            ]

            if not selected_physicals:
                print("[AVISO] Nenhuma interface válida foi selecionada.")
                continue

            break
        except Exception:
            print("[ERRO] Seleção inválida.")

    # 5. GERAÇÃO DO SCRIPT - BUSCA POR CONTEXTO
    final_output = banner_migracao()
    p2p_count = 0

    nova_interface_fisica = state.interface_nova_fisica.strip()
    nome_grupo_l2vpn = state.xconnect_group.strip()

    p2p_blocks = re.split(r'\s+p2p\s+', content_group)

    for block in p2p_blocks[1:]:
        lines = block.splitlines()
        if not lines:
            continue

        p2p_name = lines[0].strip()

        for line in lines:
            line_clean = line.strip()

            if line_clean.startswith("interface") and "." in line_clean:
                old_full = line_clean.replace("interface", "").strip().split()[0]
                old_phys = old_full.split('.')[0]
                vlan_id = old_full.split('.')[1]

                if old_phys in selected_physicals:
                    p2p_count += 1
                    new_full = f"{nova_interface_fisica}.{vlan_id}"

                    raw_cfg = interface_configs.get(old_full, "")
                    cleaned_cfg = []

                    for c_line in raw_cfg.splitlines():
                        cl = c_line.strip()

                        if re.match(r'^(Mon|Tue|Wed|Thu|Fri|Sat|Sun|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)', cl):
                            continue

                        if cl.lower().startswith("interface") or "l2transport" in cl.lower() or cl == "!" or not cl:
                            continue

                        cleaned_cfg.append(c_line)

                    final_output += f"!\n! >>> MIGRACAO P2P: {p2p_name} <<<\n"

                    final_output += f"interface {new_full} l2transport\n"
                    for l in cleaned_cfg:
                        final_output += f"{l}\n"

                    final_output += "l2vpn\n"
                    final_output += f" xconnect group {nome_grupo_l2vpn}\n"
                    final_output += f"  p2p {p2p_name}\n"
                    final_output += f"   no interface {old_full}\n"
                    final_output += f"   interface {new_full}\n"
                    final_output += "  exit\n"

                    final_output += f"no interface {old_full} l2transport\n"
                    final_output += "\n"
                    break

    if p2p_count == 0:
        print("\n[AVISO] Nenhuma interface antiga encontrada nos P2Ps selecionados.")
        print(f"DEBUG: Interfaces físicas buscadas: {selected_physicals}")
    else:
        filename_out = f"SCRIPT_COMPLETO_{target_id}.txt"
        with open(filename_out, 'w', encoding='utf-8') as f:
            f.write(final_output)

        print(f"\n[SUCESSO] Script gerado para {p2p_count} P2Ps!")
        print(f"Arquivo salvo: {filename_out}")

    input("\nPressione Enter para voltar...")

            
def dividir_script_por_fases(target_id):
    """
    Lê o script completo gerado (SCRIPT_COMPLETO_{ID}.txt) e o divide em 3 arquivos operacionais:
    1. PROVISIONAMENTO
    2. MIGRACAO
    3. DESPROVISIONAMENTO

    Saída limpa:
    - Sem "! P2P: ..."
    - Sem "!" solto
    - Sem linhas em branco desnecessárias
    - MIGRAÇÃO com "l2vpn" e "xconnect group" apenas uma vez
    """
    input_file = f"SCRIPT_COMPLETO_{target_id}.txt"

    if not os.path.exists(input_file):
        print(f"[ERRO] Arquivo {input_file} não encontrado. Gere o script completo primeiro.")
        return False

    with open(input_file, 'r', encoding='utf-8') as f:
        content = f.read().replace('\r', '')

    # Buffers finais
    buffer_prov = []
    buffer_mig_p2p = []
    buffer_desprov = []

    group_name_global = None
    count = 0

    # Divide o arquivo pelos blocos de migração
    blocks = re.split(r'!\s*>>>\s*MIGRACAO P2P:', content)

    for block in blocks[1:]:
        try:
            p2p_name = block.split('<<<')[0].strip()
            rest_of_block = block.split('<<<', 1)[1].strip()
        except IndexError:
            continue

        idx_l2vpn = rest_of_block.find('l2vpn')
        idx_no_int = rest_of_block.rfind('no interface')

        if idx_l2vpn == -1 or idx_no_int == -1:
            print(f"[AVISO] Bloco P2P {p2p_name} mal formatado. Pulando.")
            continue

        count += 1

        # --- PROVISIONAMENTO ---
        raw_prov = rest_of_block[:idx_l2vpn].strip()

        # Remove linhas com "!" isolado e linhas vazias
        prov_lines = [
            line.rstrip()
            for line in raw_prov.splitlines()
            if line.strip() and line.strip() != '!'
        ]

        if prov_lines:
            buffer_prov.append('\n'.join(prov_lines))

        # --- MIGRAÇÃO ---
        raw_mig = rest_of_block[idx_l2vpn:idx_no_int].strip()

        mig_lines = [line.rstrip() for line in raw_mig.splitlines() if line.strip()]
        if not mig_lines:
            continue

        # Descobrir o nome do xconnect group uma única vez
        if group_name_global is None:
            match_group = re.search(r'xconnect group\s+(.+)', raw_mig)
            if match_group:
                group_name_global = match_group.group(1).strip()

        # Extrair apenas do "p2p ..." até o "exit"
        idx_p2p = raw_mig.find('p2p ')
        if idx_p2p != -1:
            only_p2p = raw_mig[idx_p2p:].strip()

            p2p_lines = [
                line.rstrip()
                for line in only_p2p.splitlines()
                if line.strip() and line.strip() != '!'
            ]

            if p2p_lines:
                buffer_mig_p2p.append('\n'.join(p2p_lines))

        # --- DESPROVISIONAMENTO ---
        raw_desprov = rest_of_block[idx_no_int:].strip()

        desprov_lines = []
        for line in raw_desprov.splitlines():
            ls = line.strip()
            if not ls or ls == '!':
                continue
            if ls.startswith('no interface'):
                desprov_lines.append(ls)

        if desprov_lines:
            buffer_desprov.extend(desprov_lines)

    if count == 0:
        print("[AVISO] Nenhum bloco válido encontrado para divisão.")
        return False

    # Cabeçalhos enxutos
    header_prov = f"! === SCRIPT DE PROVISIONAMENTO (ID: {target_id}) ===\n"
    header_mig = f"! === SCRIPT DE MIGRACAO L2VPN (ID: {target_id}) ===\n"
    header_desprov = f"! === SCRIPT DE DESPROVISIONAMENTO (ID: {target_id}) ===\n"

    # Montagem final do provisionamento
    final_prov = header_prov
    if buffer_prov:
        final_prov += '\n'.join(buffer_prov).strip() + '\n'

    # Montagem final da migração
    final_mig = header_mig
    final_mig += "l2vpn\n"
    final_mig += f" xconnect group {group_name_global if group_name_global else ''}\n"
    if buffer_mig_p2p:
        final_mig += '\n'.join(buffer_mig_p2p).strip() + '\n'

    # Montagem final do desprovisionamento
    final_desprov = header_desprov
    if buffer_desprov:
        final_desprov += '\n'.join(buffer_desprov).strip() + '\n'

    file_prov = f"SCRIPT_PROVISIONAMENTO_{target_id}.txt"
    file_mig = f"SCRIPT_MIGRACAO_{target_id}.txt"
    file_desprov = f"SCRIPT_DESPROVISIONAMENTO_{target_id}.txt"

    try:
        with open(file_prov, 'w', encoding='utf-8') as f:
            f.write(final_prov)

        with open(file_mig, 'w', encoding='utf-8') as f:
            f.write(final_mig)

        with open(file_desprov, 'w', encoding='utf-8') as f:
            f.write(final_desprov)

        print(f"\n[SUCESSO] Script dividido em 3 fases para {count} P2Ps:")
        print(f"  1. {file_prov}")
        print(f"  2. {file_mig}")
        print(f"  3. {file_desprov}")
        return True

    except Exception as e:
        print(f"[ERRO] Falha ao salvar arquivos divididos: {e}")
        return False

def gerar_script_rollback(target_id):
    """
    Lê o SCRIPT_COMPLETO_{ID}.txt e gera um script reverso.
    Objetivo: Retirar a interface NOVA do grupo L2VPN e devolver a ANTIGA.

    Saída final:
    - Sem '! ROLLBACK P2P: ...'
    - Sem '!' solto
    - Sem repetir 'l2vpn' e 'xconnect group' em cada bloco
    - Apenas blocos p2p em sequência
    """
    input_file = f"SCRIPT_COMPLETO_{target_id}.txt"

    if not os.path.exists(input_file):
        print(f"[ERRO] Arquivo {input_file} não encontrado. Gere o script completo primeiro.")
        return False

    with open(input_file, 'r', encoding='utf-8') as f:
        content = f.read().replace('\r', '')

    buffer_p2p = []
    group_name_global = None
    count = 0

    # Divide pelos blocos originais do script completo
    blocks = re.split(r'!\s*>>>\s*MIGRACAO P2P:', content)

    for block in blocks[1:]:
        try:
            p2p_name = block.split('<<<')[0].strip()
        except IndexError:
            continue

        match_group = re.search(r'xconnect group\s+([^\n\r]+)', block)
        match_no_int = re.search(r'^\s+no interface\s+([^\s]+)', block, re.MULTILINE)
        match_new_int = re.search(r'^\s+interface\s+([^\s]+)', block, re.MULTILINE)

        if match_group and match_no_int and match_new_int:
            count += 1

            group_name = match_group.group(1).strip()
            old_interface = match_no_int.group(1).strip()
            new_interface = match_new_int.group(1).strip()

            if group_name_global is None:
                group_name_global = group_name

            p2p_block = []
            p2p_block.append(f"  p2p {p2p_name}")
            p2p_block.append(f"   no interface {new_interface}")
            p2p_block.append(f"   interface {old_interface}")
            p2p_block.append("  exit")

            buffer_p2p.append('\n'.join(p2p_block))
        else:
            print(f"[AVISO] Não foi possível identificar interfaces para rollback no P2P: {p2p_name}")

    if count == 0:
        print("[AVISO] Nenhum bloco válido encontrado para rollback.")
        return False

    header = (
        f"! === SCRIPT DE ROLLBACK (ID: {target_id}) ===\n"
        f"! USO EMERGENCIAL: Reverte o tráfego para as interfaces antigas.\n"
    )

    final_output = header
    final_output += "l2vpn\n"
    final_output += f" xconnect group {group_name_global if group_name_global else ''}\n"
    final_output += '\n'.join(buffer_p2p).strip() + '\n'

    file_rollback = f"SCRIPT_ROLLBACK_{target_id}.txt"

    try:
        with open(file_rollback, 'w', encoding='utf-8') as f:
            f.write(final_output)

        print(f"\n[SUCESSO] Script de Rollback gerado para {count} P2Ps.")
        print(f"Arquivo de emergência: {file_rollback}")
        return True

    except Exception as e:
        print(f"[ERRO] Falha ao salvar rollback: {e}")
        return False

def buscar_neighbors_bgp_vlans():
    """
    Função de VERIFICAÇÃO (NX-OS / IOS): cruza VLANs da coleta com neighbors BGP AS15525.
    Apenas comandos SHOW - NENHUM COMANDO DE CONFIGURAÇÃO.
    """
    AS_ALVO = "15525"

    if not state.username or not state.password:
        print("[ERRO] Usuário e senha não configurados.")
        print("Preencha pelo menos USUARIO e SENHA no Menu 1.")
        input("Enter...")
        return

    # 1. ESCOLHER COLETA
    files = os.listdir('.')
    ids_group = {f.split('_')[0] for f in files
                 if f.endswith('_Group.txt') and f.split('_')[0].isdigit()}
    ids_interfaces = {f.split('_')[0] for f in files
                      if f.endswith('_Interfaces.txt') and f.split('_')[0].isdigit()}
    valid_ids = sorted(ids_group.intersection(ids_interfaces))

    if not valid_ids:
        print("[ERRO] Nenhuma coleta válida encontrada (Group + Interfaces).")
        input("Enter...")
        return

    while True:
        print("\n--- COLETAS DISPONÍVEIS ---")
        print(", ".join(valid_ids))
        target_id = input("Digite o número da coleta que deseja analisar: ").strip()
        if not target_id:
            print("[AVISO] Digite um ID.")
            continue
        if not target_id.isdigit():
            print("[AVISO] O ID deve conter apenas números.")
            continue
        if target_id not in valid_ids:
            print("[AVISO] ID inválido. Escolha um dos IDs disponíveis.")
            continue
        break

    try:
        with open(f"{target_id}_Interfaces.txt", 'r', encoding='utf-8') as f:
            content_interfaces = f.read().replace('\r', '')
    except FileNotFoundError:
        print(f"[ERRO] Arquivo {target_id}_Interfaces.txt não encontrado.")
        input("Enter...")
        return

    # 2. EXTRAIR VLANs
    vlan_matches = re.findall(r'second-dot1q\s+(\d+)', content_interfaces)
    unique_vlans = sorted(set(vlan_matches), key=lambda x: int(x))

    if not unique_vlans:
        print("[AVISO] Nenhuma VLAN encontrada nos arquivos de interfaces.")
        input("Enter...")
        return

    print(f"\n[INFO] Total de VLANs encontradas na coleta: {len(unique_vlans)}")

    # 3. PEDIR IPs
    equipamentos_ips = []
    print("\nDigite os IPs dos equipamentos onde deseja procurar as VLANs.")
    print("Pressione Enter vazio para finalizar.")
    while True:
        ip = input("IP do equipamento: ").strip()
        if not ip:
            break
        if re.match(r'^\d{1,3}(\.\d{1,3}){3}$', ip):
            equipamentos_ips.append(ip)
        else:
            print("[AVISO] IP inválido. Exemplo: 10.10.10.1")

    if not equipamentos_ips:
        print("[ERRO] Nenhum IP informado.")
        input("Enter...")
        return

    print(f"\n[INFO] Equipamentos informados: {', '.join(equipamentos_ips)}")

    # --- Helpers internos ---
    def eh_erro_cli(out):
        o = out.lower()
        return any(e in o for e in (
            "invalid input", "invalid range", "invalid interface",
            "% invalid", "ambiguous command", "incomplete command"
        ))

    def extrair_vrf(cfg):
        # NX-OS: "vrf member X" | IOS: "vrf forwarding X" / "ip vrf forwarding X"
        m = re.search(r'^\s*(?:ip\s+)?vrf\s+(?:member|forwarding)\s+(\S+)',
                      cfg, re.IGNORECASE | re.MULTILINE)
        return m.group(1).strip() if m else None

    def extrair_ip(cfg):
        # NX-OS: "ip address 10.0.0.1/29 [secondary]" | IOS: "ip address 10.0.0.1 255.255.255.248"
        m = re.search(r'^\s*ip address\s+(\d+\.\d+\.\d+\.\d+/\d+)',
                      cfg, re.IGNORECASE | re.MULTILINE)
        if m:
            return m.group(1)
        m = re.search(r'^\s*ip address\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)',
                      cfg, re.IGNORECASE | re.MULTILINE)
        if m:
            return f"{m.group(1)} {m.group(2)}"
        return None

    def extrair_hsrp_vip(cfg):
        m = re.search(r'^\s+ip\s+(\d+\.\d+\.\d+\.\d+)\s*$', cfg, re.MULTILINE)
        return m.group(1) if m else None

    def comandos_bgp(vrf):
        # Lista de comandos a tentar (NX-OS primeiro, depois IOS)
        if vrf:
            return [
                f"show bgp vrf {vrf} ipv4 unicast summary",
                f"show ip bgp summary vrf {vrf}",
                f"show ip bgp vpnv4 vrf {vrf} summary",
            ]
        return [
            "show bgp ipv4 unicast summary",
            "show ip bgp summary",
        ]

    def parse_neighbors(output):
        """
        Linha NX-OS: Neighbor V AS MsgRcvd MsgSent TblVer InQ OutQ Up/Down State/PfxRcd
        Só aceita neighbors com AS == AS_ALVO e sessão Established (State/PfxRcd numérico).
        """
        neighbors = []
        for line in output.splitlines():
            parts = line.split()
            if len(parts) < 10:
                continue
            if not re.match(r'^\d+\.\d+\.\d+\.\d+$', parts[0]):
                continue
            if parts[2] != AS_ALVO:
                continue
            estado = parts[-1]
            if not estado.isdigit():   # Idle, Active, Connect, Shut (Admin), etc.
                continue
            neighbors.append(line.strip())
        return neighbors

    # 4. ESTRUTURAS DE CONTROLE
    relatorio = [f"RELATÓRIO BGP NEIGHBORS x VLANs (Coleta: {target_id})", "=" * 80]
    total_vlans = len(unique_vlans)
    vlans_pendentes = list(unique_vlans)
    vlans_encontradas_info = []
    tentativas_por_vlan = {vlan: [] for vlan in unique_vlans}

    # 5. PROCESSAMENTO POR EQUIPAMENTO
    for idx_equip, equip_ip in enumerate(equipamentos_ips, 1):
        if not vlans_pendentes:
            print("\n[INFO] Todas as VLANs já foram encontradas. Encerrando validação.")
            break

        print("\n" + "=" * 80)
        print(f"[EQUIPAMENTO {idx_equip}/{len(equipamentos_ips)}] Conectando em {equip_ip}")
        print(f"[INFO] VLANs pendentes: {len(vlans_pendentes)}")
        print("=" * 80)

        try:
            device = {
                'device_type': 'cisco_nxos',
                'host': equip_ip,
                'username': state.username,
                'password': state.password,
                'global_delay_factor': 3,
                'banner_timeout': 60,
                'auth_timeout': 60,
                'timeout': 60,
            }
            conn = ConnectHandler(**device)

            try:
                conn.send_command("terminal length 0", read_timeout=30)
            except Exception:
                pass

            hostname = equip_ip
            try:
                hostname = conn.find_prompt().replace("#", "").replace(">", "").strip()
            except Exception:
                pass

            vlans_restantes = []

            for idx_vlan, vlan_id in enumerate(vlans_pendentes, 1):
                progresso_global = total_vlans - len(vlans_pendentes) + idx_vlan
                print(f"[{progresso_global}/{total_vlans}] Verificando VLAN {vlan_id} em {hostname} ({equip_ip})")
                tentativas_por_vlan[vlan_id].append(f"{hostname}_{equip_ip}")

                try:
                    vlan_output = conn.send_command(
                        f"show running-config interface Vlan{vlan_id}",
                        read_timeout=60
                    ).replace('\r', '')

                    if eh_erro_cli(vlan_output) or not vlan_output.strip():
                        print(f"   └─ VLAN {vlan_id} não existe em {hostname}")
                        vlans_restantes.append(vlan_id)
                        continue

                    if not re.search(rf'^\s*interface\s+Vlan{vlan_id}\b',
                                     vlan_output, re.IGNORECASE | re.MULTILINE):
                        print(f"   └─ VLAN {vlan_id} não encontrada em {hostname}")
                        vlans_restantes.append(vlan_id)
                        continue

                    vrf_real = extrair_vrf(vlan_output)
                    vrf_name = vrf_real if vrf_real else "default (sem VRF)"

                    ip_raw = extrair_ip(vlan_output)
                    vip = extrair_hsrp_vip(vlan_output)
                    tem_hsrp = bool(re.search(r'^\s*(hsrp|standby)\b', vlan_output,
                                              re.IGNORECASE | re.MULTILINE))
                    vlan_ip = ip_raw if ip_raw else "IP_NAO_IDENTIFICADO"
                    if tem_hsrp:
                        vlan_ip += f" (HSRP VIP: {vip})" if vip else " (HSRP)"

                    print(f"   └─ VLAN {vlan_id} encontrada | VRF: {vrf_name} | IP: {vlan_ip}")

                    # BGP: tenta comandos NX-OS e depois IOS até um funcionar
                    bgp_output = ""
                    for cmd in comandos_bgp(vrf_real):
                        out = conn.send_command(cmd, read_timeout=90).replace('\r', '')
                        if not eh_erro_cli(out):
                            bgp_output = out
                            break

                    neighbors = parse_neighbors(bgp_output)
                    print(f"   └─ Neighbors válidos (AS{AS_ALVO}, Established): {len(neighbors)}")

                    vlans_encontradas_info.append({
                        "hostname": hostname,
                        "ip_equipamento": equip_ip,
                        "vlan": vlan_id,
                        "vrf": vrf_name,
                        "ip_vlan": vlan_ip,
                        "neighbors": neighbors
                    })

                except Exception as e_vlan:
                    print(f"   └─ [ERRO] VLAN {vlan_id} em {hostname}: {e_vlan}")
                    vlans_restantes.append(vlan_id)

            conn.disconnect()
            vlans_pendentes = vlans_restantes

            print(f"\n[RESUMO {hostname}]")
            print(f"- VLANs ainda pendentes após este equipamento: {len(vlans_pendentes)}")

        except (NetmikoTimeoutException, NetmikoAuthenticationException) as e:
            print(f"[ERRO] Falha de conexão/autenticação em {equip_ip}: {e}")
            print("[INFO] Todas as VLANs permanecem pendentes para o próximo equipamento.")
            continue
        except Exception as e:
            print(f"[ERRO] Falha geral em {equip_ip}: {e}")
            print("[INFO] Todas as VLANs permanecem pendentes para o próximo equipamento.")
            continue

    # 6. RELATÓRIO FINAL
    if vlans_encontradas_info:
        relatorio.append("")
        equipamento_atual = None
        for item in vlans_encontradas_info:
            cabecalho_eq = f"{item['hostname']}_{item['ip_equipamento']}"
            if cabecalho_eq != equipamento_atual:
                equipamento_atual = cabecalho_eq
                relatorio.append(f"\nEquipamento {cabecalho_eq}")

            relatorio.append(f"\tVLAN {item['vlan']}")
            relatorio.append(f"\t\tIP: {item['ip_vlan']}")
            relatorio.append(f"\t\tVRF: {item['vrf']}")
            relatorio.append("\t\tNeighbor:")
            if item["neighbors"]:
                for neigh in item["neighbors"]:
                    relatorio.append(f"\t\t\t{neigh}")
            else:
                relatorio.append(f"\t\t\tNenhum neighbor válido encontrado com AS{AS_ALVO}")
            relatorio.append("")

    relatorio.append("")
    relatorio.append(f"INTERFACES VLANs NÃO ENCONTRADAS ({len(vlans_pendentes)})")
    relatorio.append("=" * 60)
    if vlans_pendentes:
        for vlan_id in vlans_pendentes:
            tentativas = ", ".join(tentativas_por_vlan.get(vlan_id, []))
            relatorio.append(f"VLAN {vlan_id} - Tentado em: {tentativas}")
    else:
        relatorio.append("Nenhuma. Todas as VLANs foram encontradas.")

    # 7. SALVAR
    filename = f"RELATORIO_BGP_VLANS_{target_id}.txt"
    try:
        with open(filename, 'w', encoding='utf-8') as f:
            f.write('\n'.join(relatorio))
        print("\n" + "=" * 80)
        print(f"[SUCESSO] Relatório salvo: {filename}")
        print("[RESUMO FINAL]")
        print(f"- VLANs totais: {total_vlans}")
        print(f"- VLANs encontradas: {len(vlans_encontradas_info)}")
        print(f"- VLANs não encontradas: {len(vlans_pendentes)}")
        print("=" * 80)
    except Exception as e:
        print(f"[ERRO] Falha ao salvar relatório: {e}")

    input("\nPressione Enter para voltar...")


def gerarscriptmigracao():
    import csv

    def get_next_short_id_any():
        valid_ids = set()

        for nome in os.listdir('.'):
            nome = nome.strip()

            m_inicio = re.match(r'^(\d{4})_', nome)
            if m_inicio:
                valid_ids.add(int(m_inicio.group(1)))

            m_group = re.match(r'^(\d{4})_Group\.txt$', nome)
            if m_group:
                valid_ids.add(int(m_group.group(1)))

            m_int = re.match(r'^(\d{4})_Interfaces\.txt$', nome)
            if m_int:
                valid_ids.add(int(m_int.group(1)))

            m_script = re.match(r'^SCRIPT_COMPLETO_(\d{4})\.txt$', nome)
            if m_script:
                valid_ids.add(int(m_script.group(1)))

        if not valid_ids:
            return "0001"

        return f"{max(valid_ids) + 1:04d}"

    def normalizar_interface(intf):
        if not intf:
            return ""

        s = intf.strip()

        prefix_map = [
            ("HundredGigE", "Hu"),
            ("TenGigE", "Te"),
            ("GigabitEthernet", "Gi"),
            ("Bundle-Ether", "BE"),
            ("BundleEther", "BE"),
            ("FastEthernet", "Fa"),
            ("Ethernet", "Eth"),
            ("Loopback", "Lo"),
            ("Vlan", "Vl"),
            ("Port-channel", "Po"),
            ("Port-Channel", "Po"),
            ("Tunnel", "Tu"),
            ("MgmtEth", "Mg"),
            ("Null", "Nu"),
            ("Hu", "Hu"),
            ("Te", "Te"),
            ("Gi", "Gi"),
            ("BE", "BE"),
            ("Fa", "Fa"),
            ("Eth", "Eth"),
            ("Lo", "Lo"),
            ("Vl", "Vl"),
            ("Po", "Po"),
            ("Tu", "Tu"),
            ("Mg", "Mg"),
            ("Nu", "Nu"),
        ]

        for long_name, short_name in prefix_map:
            if s.startswith(long_name):
                return short_name + s[len(long_name):]

        return s

    def extrair_interfaces_do_txt(file_path):
        if not os.path.exists(file_path):
            print(f"[ERRO] Arquivo não encontrado: {file_path}")
            return []

        with open(file_path, "r", encoding="utf-8") as f:
            linhas = [l.strip() for l in f.read().splitlines() if l.strip()]

        interfaces = []
        for linha in linhas:
            if linha.startswith("!!"):
                continue

            if linha.lower().startswith("interface "):
                linha = linha.split(None, 1)[1].strip()

            linha = linha.split()[0].strip()

            if "." in linha:
                interfaces.append(linha)

        return list(dict.fromkeys(interfaces))

    def carregar_xconnect_csv(csv_path):
        mapa = {}

        with open(csv_path, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)

            for row in reader:
                grupo = (row.get("grupo") or "").strip()
                nome_grupo = (row.get("nome_grupo") or "").strip()
                st1 = (row.get("st1") or "").strip()
                int1 = (row.get("int1") or "").strip()
                st2 = (row.get("st2") or "").strip()
                int2 = (row.get("int2") or "").strip()
                stt = (row.get("stt") or "").strip()

                if not grupo or not nome_grupo:
                    continue

                if grupo.lower() in {"legend", "sb", "lu"}:
                    continue

                if not int1 and not int2:
                    continue

                if int1:
                    mapa[normalizar_interface(int1)] = {
                        "group": grupo,
                        "p2p": nome_grupo,
                        "side": "int1",
                        "status": st1
                    }

                if int2:
                    mapa[normalizar_interface(int2)] = {
                        "group": grupo,
                        "p2p": nome_grupo,
                        "side": "int2",
                        "status": st2
                    }

        return mapa

    if not state.ip or not state.username or not state.password:
        print("[ERRO] Configure IP, USUARIO e SENHA no Menu 1.")
        input("Pressione Enter...")
        return

    if not state.interface_nova_fisica:
        print("[ERRO] Configure a INTERFACE NOVA FÍSICA no Menu 1.")
        input("Pressione Enter...")
        return

    csv_file_name = input("\nDigite o nome do ficheiro TXT/CSV com a lista de grupos: ").strip()
    if not csv_file_name:
        print("[ERRO] Nenhum ficheiro informado.")
        input("Pressione Enter...")
        return

    if not os.path.exists(csv_file_name):
        print(f"[ERRO] Arquivo não encontrado: {csv_file_name}")
        input("Pressione Enter...")
        return

    arquivo_lista = input("Digite o nome do ficheiro TXT com a lista de interfaces: ").strip()
    if not arquivo_lista:
        print("[ERRO] Nenhum ficheiro de interfaces informado.")
        input("Pressione Enter...")
        return

    interfaces_alvo = extrair_interfaces_do_txt(arquivo_lista)
    if not interfaces_alvo:
        print("[ERRO] Nenhuma interface válida encontrada no ficheiro.")
        input("Pressione Enter...")
        return

    mapa_csv = carregar_xconnect_csv(csv_file_name)
    if not mapa_csv:
        print("[ERRO] Não foi possível carregar informações válidas do CSV/TXT.")
        input("Pressione Enter...")
        return

    net_connect = criar_conexao()
    if not net_connect:
        input("Falha na conexão inicial. Pressione Enter...")
        return

    conn_wrapper = [net_connect]
    collection_id = get_next_short_id_any()

    backup_interfaces = []
    final_output = banner_migracao()
    p2p_count = 0
    grupos_encontrados = set()
    interfaces_nao_encontradas = []
    interfaces_sem_backup = []

    nova_interface_fisica = state.interface_nova_fisica.strip()

    try:
        print(f"\n>>> INICIANDO MIGRACAO DIRETA ID: {collection_id} <<<")
        print(f"[INFO] Total de interfaces informadas: {len(interfaces_alvo)}")

        for idx, old_full in enumerate(interfaces_alvo, 1):
            print(f"\n[{idx}/{len(interfaces_alvo)}] Processando {old_full}")

            old_norm = normalizar_interface(old_full)
            registro = mapa_csv.get(old_norm)

            if not registro:
                print(f"[AVISO] Interface não encontrada no arquivo de grupos: {old_full}")
                interfaces_nao_encontradas.append(old_full)
                continue

            group_name = registro["group"].strip()
            p2p_name = registro["p2p"].strip()
            grupos_encontrados.add(group_name)

            if "." not in old_full:
                print(f"[AVISO] Interface sem VLAN/subinterface: {old_full}")
                interfaces_nao_encontradas.append(old_full)
                continue

            vlan_id = old_full.split(".")[-1]
            new_full = f"{nova_interface_fisica}.{vlan_id}"

            raw_cfg = enviar_comando_resiliente(
                conn_wrapper,
                f"show run interface {old_full}",
                f"Backup da interface {old_full}"
            )

            raw_cfg = raw_cfg.replace('\r', '').strip()

            erros_comuns = [
                "% Invalid input",
                "% Interface not found",
                "No such configuration item",
                "Invalid input detected",
                "does not exist"
            ]

            if not raw_cfg or any(err.lower() in raw_cfg.lower() for err in erros_comuns):
                print(f"[AVISO] Não foi possível obter configuração válida da interface {old_full}.")
                interfaces_sem_backup.append(old_full)
                continue

            backup_interfaces.append(f"!!START_INT:{old_full}\n{raw_cfg}\n!!END_INT\n")

            cleaned_cfg = []
            for c_line in raw_cfg.splitlines():
                cl = c_line.strip()

                if re.match(r'^(Mon|Tue|Wed|Thu|Fri|Sat|Sun|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)', cl):
                    continue
                if cl.lower().startswith("building configuration"):
                    continue
                if cl.lower().startswith("current configuration"):
                    continue
                if cl.lower().startswith("interface"):
                    continue
                if "l2transport" in cl.lower():
                    continue
                if cl in {"!", "end"} or not cl:
                    continue

                cleaned_cfg.append(c_line.rstrip())

            p2p_count += 1

            final_output += "!\n"
            final_output += f"! >>> MIGRACAO P2P: {p2p_name} <<<\n"
            final_output += f"interface {new_full} l2transport\n"
            for linha in cleaned_cfg:
                final_output += f"{linha}\n"

            final_output += "l2vpn\n"
            final_output += f" xconnect group {group_name}\n"
            final_output += f" p2p {p2p_name}\n"
            final_output += f" no interface {old_full}\n"
            final_output += f" interface {new_full}\n"
            final_output += " exit\n"
            final_output += f"no interface {old_full} l2transport\n"
            final_output += "\n"

            print(f"[OK] {old_full} -> {new_full} | Grupo: {group_name} | P2P: {p2p_name}")

        if p2p_count == 0:
            print("\n[AVISO] Nenhuma interface válida foi processada.")
            if interfaces_nao_encontradas:
                print("[INFO] Interfaces não encontradas no arquivo de grupos:")
                for item in interfaces_nao_encontradas:
                    print(f" - {item}")
            input("\nPressione Enter para voltar...")
            return

        file_backup = f"{collection_id}_Interfaces.txt"
        with open(file_backup, "w", encoding="utf-8") as f:
            f.write("\n".join(backup_interfaces))

        filename_out = f"SCRIPT_COMPLETO_{collection_id}.txt"
        with open(filename_out, "w", encoding="utf-8") as f:
            f.write(final_output)

        state.last_collection_id = collection_id

        separacao_ok = dividir_script_por_fases(collection_id)

        print("\n" + "=" * 70)
        print(f"[SUCESSO] Script gerado para {p2p_count} P2Ps!")
        print(f"[INFO] ID gerado: {collection_id}")
        print(f"[INFO] Arquivo salvo: {filename_out}")
        print(f"[INFO] Backup salvo: {file_backup}")

        if separacao_ok:
            print("[INFO] Script separado com sucesso em PROVISIONAMENTO / MIGRACAO / DESPROVISIONAMENTO.")
        else:
            print("[AVISO] O script completo foi gerado, mas a separação falhou.")

        if grupos_encontrados:
            print("\n[INFO] Groups encontrados no arquivo:")
            for g in sorted(grupos_encontrados):
                print(f" - {g}")

        if interfaces_nao_encontradas:
            print("\n[AVISO] Interfaces não encontradas no arquivo:")
            for i in interfaces_nao_encontradas:
                print(f" - {i}")

        if interfaces_sem_backup:
            print("\n[AVISO] Interfaces sem backup/config válida:")
            for i in interfaces_sem_backup:
                print(f" - {i}")

        print("=" * 70)

    except Exception as e:
        print(f"[ERRO] Falha durante a geração do script: {e}")

    finally:
        try:
            conn_wrapper[0].disconnect()
        except:
            pass

    input("\nPressione Enter para voltar...")
    
# --- LOOP PRINCIPAL ---
def main():
    while True:
        clear_screen()
        print("=== AUTOMACAO CISCO IOS XR v2.0 ===")
        print("1. CONFIGURACAO")
        print("2. COLETAR (Retry Auto + IDs Curtos)")
        print("3. GERAR SCRIPT")
        print("4. DIVIDIR SCRIPT POR FASES")
        print("5. GERAR SCRIPT DE ROLLBACK")
        print("6. BGP NEIGHBORS x VLANs")
        print("7. MIGRACAO DIRETA POR LISTA DE INTERFACES")
        print("0. SAIR")

        opt = input("\nEscolha: ").strip()

        if opt == '1':
            menu_configuracao()

        elif opt == '2':
            executar_coleta()

        elif opt == '3':
            gerar_script_migracao()

        elif opt == '4':
            t_id = state.last_collection_id

            if not t_id:
                t_id = input("Digite o ID da coleta (ex: 0001): ").strip()

            if t_id:
                dividir_script_por_fases(t_id)

            input("\nPressione Enter para continuar...")

        elif opt == '5':
            t_id = state.last_collection_id

            if not t_id:
                t_id = input("Digite o ID da coleta para gerar Rollback (ex: 0001): ").strip()

            if t_id:
                gerar_script_rollback(t_id)

            input("\nPressione Enter para continuar...")

        elif opt == '6':
            buscar_neighbors_bgp_vlans()

        elif opt == '7':
            gerarscriptmigracao()

        elif opt == '0':
            print("Saindo...")
            break

        else:
            print("[ERRO] Opção inválida.")
            input("Pressione Enter para continuar...")


if __name__ == "__main__":
    main()
