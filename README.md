# stack-control

`stackctl` gerencia stacks `docker compose` agrupadas por **sistema**: cada sistema é uma
pasta com um `compose.yaml`, e o `stackctl` sobe, para, reinicia e mostra o
estado do sistema inteiro ou de serviços específicos.

Há duas interfaces sobre o mesmo núcleo: a CLI (`stackctl up xpto`) e a TUI
(`stackctl tui`), uma tela no terminal com todos os sistemas, logs ao vivo,
sobrescritas de variáveis e detalhes (volumes, redes, imagens, arquivos).

## Instalação

Requer Python 3.11+ e Docker com o plugin Compose v2.

```bash
# direto do repositório, isolado, com o comando `stackctl` no PATH
uv tool install git+https://github.com/Ritotsume/stack-control
# ou
pipx install git+https://github.com/Ritotsume/stack-control

# a partir de um clone, para desenvolver (mudanças valem na hora)
git clone https://github.com/Ritotsume/stack-control
uv tool install --editable ./stack-control
```

O projeto se chama `stack-control`; o comando, o módulo Python e as pastas
de configuração (`~/.config/stackctl`, `~/.local/state/stackctl`) usam o nome
curto `stackctl`.

Autocompletar (bash, zsh ou fish), inclusive nomes de sistemas:

```bash
stackctl --install-completion
```

## Configuração

```bash
stackctl config init   # cria ~/.config/stackctl/config.toml
stackctl config show   # valida e lista os sistemas resolvidos
```

```toml
# Cada subpasta com compose.yaml / compose.yml / docker-compose.yaml /
# docker-compose.yml vira um sistema com o nome da pasta.
[[roots]]
path = "~/sistemas"
ignore = ["pasta-que-nao-e-sistema"]   # opcional

# Sistema avulso, fora de qualquer root
[systems.xxp]
path = "~/outro-lugar/xxp"

# Complementa um sistema descoberto (sem 'path')
[systems.xpto]
compose_files = ["compose.yaml", "compose.dev.yaml"]   # vira -f ... -f ...
project_name = "xpto"                                    # vira -p xpto
host_gateway = ["server"]   # ver "Sobrescrita de variáveis"

# Sobrescritas de variáveis (precisa vir DEPOIS das chaves de [systems.xpto])
[systems.xpto.env]
XXP_SYSTEM = "http://host.docker.internal:8088"
DEBUG = { value = "1", enabled = false, services = ["server"] }
```

- Pode haver várias `[[roots]]`. Dois sistemas com o mesmo nome em roots
  diferentes geram erro; resolva com `ignore`.
- Uma pasta conta como sistema se tiver um dos quatro nomes padrão de compose
  ou se o `.env` dela definir `COMPOSE_FILE`.
- Caminhos relativos são resolvidos a partir da pasta do `config.toml`; `~` é expandido.
- Chaves desconhecidas geram erro, para pegar erros de digitação.
- Outro arquivo: `stackctl -c outro.toml ...` ou `STACKCTL_CONFIG=outro.toml`.
  O autocompletar sempre lê o arquivo padrão (ou `STACKCTL_CONFIG`).

## Uso

```bash
stackctl list                       # todos os sistemas e o estado de cada um
stackctl status xpto                # serviços, estado, saúde e portas

stackctl up xpto                    # docker compose up -d
stackctl up xpto server             # só um serviço
stackctl up xpto --build
stackctl stop xpto [servico...]
stackctl start xpto [servico...]
stackctl restart xpto [servico...]
stackctl down xpto                  # remove containers e redes; mantém volumes

stackctl logs xpto server -f --tail 50
stackctl compose xpto exec server bash   # repassa qualquer comando ao compose
stackctl cmd xpto up -d server           # mostra o comando equivalente

stackctl -n down xpto               # --dry-run: só mostra o comando
```

Estados no `list` (a coluna CONFIG mostra sobrescritas ativas e containers
desatualizados):

| Estado           | Significado                                         |
|------------------|-----------------------------------------------------|
| `rodando`        | todos os serviços definidos com container rodando   |
| `parcial`        | parte dos serviços rodando (ou nunca criados)       |
| `parado`         | há containers, nenhum rodando                       |
| `sem containers` | nada criado (nunca subiu ou passou por `down`)      |

## TUI

```bash
stackctl tui
```

![TUI](docs/tui.png)

Esquerda, metade a metade: sistemas (estado, serviços rodando/total, `⚠`
config pendente, `env:N` sobrescritas ativas, `gw` host_gateway) e os detalhes
do sistema selecionado em abas (Volumes, Redes, Imagens, Arquivos). Direita:
serviços, sobrescritas e logs. Listas longas rolam dentro do próprio painel.

| Tecla | Ação |
|-------|------|
| `u` / `s` / `r` | subir / parar / reiniciar o sistema |
| `U` / `S` / `R` | o mesmo, só para o serviço destacado na tabela |
| `b` | subir com `--build` |
| `d` | down (pede confirmação; volumes são mantidos) |
| `l` | logs: todos os serviços ⇄ só o destacado |
| `n` | nova sobrescrita de variável |
| `Enter` | nas abas de detalhes: painel completo do item (volume: driver, caminho no host, onde cada serviço monta; rede: subnet, gateway, conectados; imagem: tags, ID, contexto de build; arquivo: caminho, data). `c` copia o valor da linha |
| `Enter` / `espaço` / `x` | na tabela de sobrescritas: editar / ligar-desligar / remover |
| `c` | copia o comando `docker compose` equivalente |
| `/` | filtra sistemas (`Esc` limpa) |
| `F5` | atualiza tudo, inclusive tamanhos de volumes |
| `Tab` | alterna entre os painéis |
| `Ctrl+P` | paleta de comandos (inclui trocar o tema) |
| `q` | sair |

Comportamento:

- A tela se atualiza a cada 2 s com um `docker ps` e um `docker compose ps`
  do sistema selecionado. A comparação de hashes (`⚠ pendente`) usa um cache
  de 20 s, renovado na hora após qualquer ação ou edição, e com `F5`.
- Editar o `config.toml` por fora é detectado e recarregado sozinho.
- A saída das ações (up, stop...) aparece no painel de logs com o prefixo
  `stackctl`, e o resultado vem numa notificação.
- O tamanho dos volumes vem de `docker system df -v`, que varre o host e pode
  levar alguns segundos; é calculado em segundo plano e reaproveitado por 60 s.
- `c` copia via OSC 52, que precisa de suporte do terminal (Windows Terminal,
  kitty, WezTerm, Alacritty, foot e tmux com `set-clipboard on`, entre outros).
  O comando também aparece na notificação.
- O tema padrão é o **Orbita**, com a paleta do
  [orbita.nvim](https://github.com/Ritotsume/orbita.nvim). Os temas do Textual
  (Tokyo Night, Nord, Gruvbox, Catppuccin…) continuam no `Ctrl+P`.
- Tema e último sistema aberto ficam em `~/.local/state/stackctl/tui.json`.

## Sobrescrita de variáveis

Para apontar o XPTO para um XXP local sem editar o `.env` do XPTO:

```bash
stackctl env set xpto XXP_SYSTEM=http://host.docker.internal:8088 -s server --apply
stackctl env show xpto              # valor sobrescrito x valor no .env
stackctl env disable xpto XXP_SYSTEM --apply   # volta ao .env, mantém o valor salvo
stackctl env enable  xpto XXP_SYSTEM --apply
stackctl env unset   xpto XXP_SYSTEM --apply   # apaga a sobrescrita
```

- `-s/--service` limita a variável a serviços (repita para vários); sem ele,
  vale para todos. Ao alterar uma variável existente sem `-s`, os serviços
  dela são mantidos.
- `--apply` roda `up` em seguida. Sem ele, o `list`/`status` mostram
  "⚠ pendente" até você rodar `stackctl up <sistema>`.
- Os comandos `env` editam o `config.toml` preservando comentários, e
  validam o resultado antes de gravar. Com `--dry-run`, nada é gravado.
- Valores são literais: `$` no valor chega ao container como `$`.

**`host.docker.internal` no Linux.** O backend roda dentro do container,
onde `localhost` é o próprio container. Para chegar a uma porta publicada no
host, use `host.docker.internal` e ligue `host_gateway` no sistema que faz a
chamada: `true` (todos os serviços) ou uma lista. Isso injeta
`extra_hosts: ["host.docker.internal:host-gateway"]`, que no Linux não vem
por padrão (Docker Desktop já tem). Se você já usa o IP da bridge
(ex.: `172.17.0.1`) e funciona, `host_gateway` é opcional.

### Como funciona

Com alguma sobrescrita ativa, o stackctl gera
`~/.local/state/stackctl/<sistema>/override.yaml` e roda o Compose com
`-f <arquivos do projeto> -f <override>`. No merge do Compose, `environment:`
do último arquivo vence `environment:` e `env_file:` da base; e, como variável
de ambiente real, também vence o `.env` lido pela aplicação (o Dotenv do
Symfony não sobrescreve variáveis reais, a menos que a app use `overload()`).

Ao receber `-f`, o Compose deixa de escolher os arquivos sozinho, então o
stackctl reproduz essa escolha (medida no Compose v5.8): `compose_files` do
config, senão `COMPOSE_FILE` do ambiente ou do `.env`, senão o arquivo padrão
(`compose.yaml` > `compose.yml` > `docker-compose.yml` > `docker-compose.yaml`)
mais o override automático do projeto (`compose.override.yml` >
`compose.override.yaml` > `docker-compose.override.yml` > `…yaml`).

Sem sobrescritas ativas, nada muda: o comando é o mesmo que você digitaria na
pasta, e um override antigo é apagado. `stackctl cmd <sistema> up -d` mostra o
comando exato, com o override, para rodar à mão.

### Containers desatualizados

O Compose grava em cada container o label `com.docker.compose.config-hash`,
igual ao que `docker compose config --hash` calcula para a config atual. O
`list` e o `status` comparam os dois. Se diferirem, o container não reflete a
config de agora, e aparece "⚠ pendente". Isso pega:

- sobrescrita ligada, desligada ou alterada sem `up`;
- `.env` ou compose editados sem `up`;
- `docker compose up` rodado à mão na pasta, sem o override.

Em todos os casos, `stackctl up <sistema>` resolve (recria só o que mudou).

## Decisões de projeto

**Os comandos são os mesmos que você digitaria na pasta.** O `stackctl` roda
`docker compose` com o diretório de trabalho na pasta do sistema e só
acrescenta `-f`/`-p` se você configurar. Por isso o nome do projeto é
decidido pelo próprio Compose (pasta, `name:` no compose ou
`COMPOSE_PROJECT_NAME` no `.env`), e os containers subidos à mão ou pela
ferramenta são os mesmos.

**Containers são associados a sistemas pela pasta**, via o label
`com.docker.compose.project.working_dir` que o Compose grava em cada
container. Assim, um compose com `name: outro-nome` continua aparecendo no
sistema certo. O `list` faz uma única chamada `docker ps` para todos os
sistemas e lê os serviços definidos (`docker compose config --services`), em
paralelo, só dos sistemas que têm containers.

**`restart` não aplica mudanças.** Ele só reinicia o processo; variáveis de
ambiente e o compose alterados só entram com `up`, que recria apenas os
serviços cuja configuração mudou. Fluxo para apontar o XPTO para um XXP
local: edite o `.env` do XPTO e rode `stackctl up xpto`.

**`--dry-run` só pula as ações.** Consultas como `status` e `list` continuam
lendo o Docker de verdade.

## Estrutura

```
src/stackctl/
  config.py     # TOML, validação e descoberta de sistemas
  configedit.py # edição do config.toml preservando comentários (tomlkit)
  overrides.py  # arquivos do projeto + geração do override de variáveis
  dotenv.py     # leitor mínimo de .env
  compose.py    # comandos docker compose de um sistema + ps + hashes
  status.py     # visão geral via labels dos containers
  runner.py     # execução de comandos (real e dry-run), isolada para testes
  paths.py      # caminhos XDG
  details.py    # volumes, redes, imagens e arquivos de um sistema
  cli.py        # CLI (Typer)
  tui/          # TUI (Textual): app.py, app.tcss, screens.py, prefs.py, themes.py
tests/        # pytest, com runner falso (não precisa de Docker)
```

O núcleo (`config`, `compose`, `status`, `details`) não depende de interface;
CLI e TUI usam os mesmos módulos.

## Desenvolvimento

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check .
```

## Licença

[MIT](LICENSE)
