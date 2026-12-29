# linux-jarvis

Um assistente de voz para o Ubuntu com GNOME. Diga “Jarvis” (ou aperte Super+J), peça
alguma coisa, e ele faz no seu computador: abre apps, lê e preenche janelas, roda
comandos, lembra do que você ensinou e avisa depois.

Ele roda como `jarvisd`, um serviço de usuário do systemd. Quem pensa é o **Claude Code**
oficial que você já tem, entrando na sua própria conta. Toda ação passa por um motor de
permissões que fica neste código, fora do alcance do Claude, das suas regras e dos seus
servidores MCP.

[English](../../README.md) · [Guia de uso (inglês)](user-guide.md) ·
[Segurança](../../SECURITY.md) · [Como contribuir](../../CONTRIBUTING.md) ·
[Avisos de terceiros](../../THIRD_PARTY.md)

> Situação: versão 1.0 em desenvolvimento. O nome “Jarvis” pode mudar antes do lançamento
> público; ele fica em um arquivo só (`src/linux_jarvis/brand.py`, veja CONTRIBUTING.md).

## O que ele faz

- **Voz e texto.** Fale com ele, ou digite `jarvis "abre o projeto"` no terminal. Ele
  responde em português ou inglês, conforme o idioma do sistema.
- **Usa os seus apps.** Lê as janelas pela árvore de acessibilidade, clica, preenche
  campos e troca de janela. Mouse e teclado só com a sua permissão, e um ícone laranja na
  barra mostra quando estão em uso.
- **Roda comandos** em uma caixa só de leitura. Comandos que mudam algo seguem o modo, e
  os que enviam, instalam ou apagam pedem o seu sim por padrão.
- **Lembra.** A memória é feita de arquivos de texto que você pode abrir e corrigir
  (`jarvis memory`). Tarefas que deram certo viram receitas que ele reaproveita.
- **Lembretes e rotinas.** Na hora marcada, cada lembrete roda como um pedido.
- **Olha sozinho** (opcional) os apps liberados e oferece ajuda; ele só pode oferecer,
  nunca agir.
- **Ouve chamadas** quando você pede, transcreve e resume.
- **Seus MCPs e suas regras.** Importa os servidores MCP que você já usa no Claude Code;
  as suas regras só podem deixá-lo mais cuidadoso.

## Requisitos

| | |
|---|---|
| Sistema | Ubuntu 24.04 ou mais novo, GNOME com Wayland (a sessão “Ubuntu”, não “no Xorg”) |
| Máquina | 8 GB de memória, 2 GB livres em disco |
| Claude | Claude Code 2.1.327 ou mais novo, instalado e com login feito (`claude auth login`) |
| Ferramentas | `uv`, `curl`, `git`, `sha256sum`, `tar` |
| Opcional | um microfone; Vaultwarden ou Bitwarden com `rbw` para logins |

Feito e rodado no Ubuntu 26.04 (GNOME 50). O Ubuntu 24.04 ainda não foi testado: o job
de CI dele está escrito, mas não rodou. KDE e outros ambientes ficam fora da versão 1.0.

## Instalação

```sh
git clone <endereço do repositório> linux-jarvis
cd linux-jarvis
packaging/install.sh --dry-run     # mostra cada passo e comando, sem mudar nada
packaging/install.sh               # instala
```

O instalador tem 11 passos e mostra cada um antes de rodar. Ele usa `sudo` só para
instalar pacotes do sistema (passo 2) e, no Ubuntu 24.04, um perfil do AppArmor para a
caixa só de leitura (passo 3). Ele também baixa o adaptador do ACP e os modelos de voz
(cada arquivo conferido pelo hash), instala a extensão Window Calls do GNOME, liga a
leitura de apps e cria dois atalhos: Super+J para falar, Super+Shift+J para parar. Cada
configuração alterada é guardada, para a remoção poder voltar atrás.

No fim, ele pede que você saia e entre de novo na sessão. Opções: `--yes` (aceita o
padrão), `--vaultwarden` (configura o `rbw`), `--remove` (veja abaixo).

## Primeira vez

Quando você entra de novo, abre um terminal com a **primeira análise**: ela confere o
sistema, o Claude Code, a leitura de apps e o microfone, lista os seus apps com uma
permissão sugerida para cada um (liberado, só quando eu pedir, bloqueado) e pergunta o
modo. Nada fica liberado até você aceitar. Se deixar para depois, cada app é perguntado
na primeira vez que for usado.

Refaça quando quiser com `jarvis setup`. Depois, diga “Jarvis, …” ou aperte Super+J.

## Comandos

Os comandos são em inglês; os textos seguem o idioma do Ubuntu.

| Comando | O que faz |
|---|---|
| `jarvis` | Liga em segundo plano; se já estiver ligado, mostra o estado |
| `jarvis "abre o projeto"` | Um pedido por texto, respondido ali mesmo; Ctrl+C cancela só aquele pedido |
| `jarvis talk` | Ouve o próximo pedido sem o nome (é o que o Super+J chama) |
| `jarvis quit` | Desliga |
| `jarvis stop` | Para na hora o que ele estiver fazendo |
| `jarvis mute` / `jarvis mute off` | Fecha / abre o microfone |
| `jarvis mode careful\|balanced\|auto` | Troca o modo; `--for 1h` por um tempo. Afrouxar pede um clique |
| `jarvis listen` / `jarvis listen off` | Transcreve o app que está tocando som |
| `jarvis watch 30s\|1m\|5m\|off` | De quanto em quanto tempo ele olha a tela sozinho |
| `jarvis status` | O que ele está fazendo agora; `--json` para scripts |
| `jarvis log` | O que ele fez e quem autorizou; `-f` acompanha ao vivo |
| `jarvis undo` | Desfaz a última ação |
| `jarvis apps` | O que cada app e site permite |
| `jarvis memory [busca]` | Mostra, busca e corrige o que ele lembra, inclusive as receitas |
| `jarvis rules` | Abre as suas regras no seu editor |
| `jarvis mcp [import\|on\|off] [nome]` | Importa, liga e desliga os seus servidores MCP |
| `jarvis setup` | Refaz a primeira análise |
| `jarvis doctor` | Confere cada peça e oferece o conserto; `--report` grava um arquivo sem dados pessoais |
| `jarvis update` | Mostra o que muda, atualiza e volta atrás se a versão nova falhar |

Texto pode vir por pipe: `npm test 2>&1 | jarvis "por que falhou?"`. Acrescente `--json`
para respostas que um script lê.

## Modos

| Ele vai… | careful (Cauteloso) | balanced (Equilibrado, padrão) | auto (Autônomo) |
|---|---|---|---|
| Ler arquivos, pesquisar, abrir apps, mudar o volume | faz | faz | faz |
| Clicar, preencher, criar e mover arquivos | pergunta | faz | faz |
| Enviar, publicar, instalar, mandar para a lixeira, mudar configurações | pergunta | pergunta | avisa e faz em 10 s, se você não cancelar |
| Olhar a tela sozinho | não | apps liberados | apps liberados |
| Pagar, usar sudo, digitar a senha mestra do cofre ou um código, apagar de vez, dar acesso a alguém | só você | só você | só você |

## Privacidade

Não há telemetria. Memória, receitas, fichas de apps, o registro de ações, os seus MCPs,
as suas regras e os endereços dos seus servidores ficam no seu PC. Tokens ficam no
chaveiro do Ubuntu e senhas no seu cofre, nunca em arquivos.

O que sai do PC:

| Para onde | O que vai | O que nunca vai |
|---|---|---|
| Claude, em cada pedido | O que você disse, a hora, o título da janela ativa e as memórias do assunto. O texto da janela vai junto quando o pedido fala dela, ou quando é um terminal ou editor liberado | Áudio, senhas do cofre e apps bloqueados |
| Claude, durante a tarefa | O que ele precisar ler: janelas, trechos de arquivos, itens dos seus MCPs e a transcrição que você mandar resumir | Chaves SSH, chaveiro e senhas do navegador |
| Claude, no olhar proativo | O texto da janela ativa, os títulos das janelas usadas e as notificações, só dos apps liberados | Imagens, janelas anônimas e apps “só quando eu pedir” |
| Microsoft, pelo Edge TTS | O texto que vai ser falado, como o resumo de um e-mail | Todo o resto |
| Seus servidores MCP (por exemplo Plane, Outline) | As buscas dele e o que você aprovar criar ou mudar | Todo o resto |

O uso do Claude sai dos limites do seu plano; `jarvis status` mostra o consumo. Chaves
de API do ambiente nunca são passadas ao Claude Code, então não há cobrança surpresa;
`jarvis status` avisa quando o próprio Claude Code está configurado com uma chave de API.

Regras que valem sempre, em qualquer modo:

- A pergunta mostra a ação real: comando, destinatário e conteúdo vêm da ação que será
  feita, não do resumo do Claude. Sem resposta em 60 segundos é “não”.
- Depois de ler texto de outra pessoa (um site, um e-mail, uma mensagem, um documento),
  enviar, publicar, instalar e apagar pedem o seu sim, até no modo Autônomo.
- Com a tela bloqueada, só valem “para” e os comandos de som; os lembretes não mostram
  detalhes.
- Chaves SSH, chaveiro, senhas do navegador e credenciais não podem ser lidos.
- Parar é imediato: “para tudo” (só “para” enquanto ele fala), Super+Shift+J ou
  `jarvis stop`.

## Limites

- **O que cada botão faz.** Um clique por posição não diz o que o botão faz, e um nome
  incomum pode passar. Por isso pagamentos e sudo nunca ficam com ele, e toda ação
  aparece no `jarvis log`.
- **Quem fala.** Com a tela desbloqueada, qualquer pessoa perto do microfone pode pedir
  algo ou dizer “sim”.
- **Um PC já invadido.** Um programa malicioso que roda com o seu usuário está fora do
  alcance dele.
- **O que continua com você:** CAPTCHAs, códigos de verificação, a senha mestra do cofre,
  pagamentos, apps de banco, sudo e apagar de vez.
- Só GNOME com Wayland; a Window Calls precisa aceitar a sua versão do GNOME
  (`jarvis doctor` avisa quando não aceita).

## Remoção

```sh
packaging/install.sh --remove
```

Tira o serviço, o ambiente, os modelos e as configurações que ele mudou (com os valores
antigos de volta). Depois pergunta se apaga também a memória e as configurações.

## Licença

MIT, veja [LICENSE](../../LICENSE). As dependências e os modelos têm as próprias
licenças; o modelo de transcrição (NVIDIA Parakeet) é CC BY 4.0. Os créditos e a lista
completa estão em [THIRD_PARTY.md](../../THIRD_PARTY.md).
