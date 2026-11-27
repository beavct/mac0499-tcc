# Avaliação — workflow Text-to-Cypher

Avalia o workflow de [`text2cypher/workflow/`](../../text2cypher/workflow) nas 66 perguntas de [`perguntas/`](../../perguntas), nos cenários da seção "Tradução de linguagem natural para Cypher" da monografia. São duas etapas, primeiro o `rodar_workflow.py` chama o modelo e grava tudo o que aconteceu em cada pergunta, e depois o `validar_resultados.py`, que roda depois e não chama nenhum modelo, compara as consultas geradas com as de referência.

## Cenários

Os cenários ficam na tabela `CENARIOS` do `rodar_workflow.py`, com o modelo e as Camadas A e B ligadas ou não. Em todos, o bloqueio de repetição e os exemplos resolvidos estão ligados e a memória do corretor, desligada (`FLAGS_COMUNS`). O resto fica no padrão do workflow (`k = 5`, `n = 10`, timeout de 60 s). O script grava os valores efetivos das flags em cada linha.

| Cenário | Modelo | Camada A | Camada B |
|---------|--------|:--------:|:--------:|
| `qwen_rag` | `qwen2.5-coder:7b` (Ollama) | sim | não |
| `qwen_rag_vg` | `qwen2.5-coder:7b` (Ollama) | sim | sim |
| `llama_rag` | `llama3.1:8b` (Ollama) | sim | não |
| `llama_rag_vg` | `llama3.1:8b` (Ollama) | sim | sim |
| `claude_rag` | Claude | sim | não |
| `claude_rag_vg` | Claude | sim | sim |
| `claude_sem_rag` | Claude | não | não |
| `claude_sem_rag_vg` | Claude | não | sim |

## Como rodar

Pré-requisitos: o Neo4j carregado, o dicionário indexado no Chroma (ver [`text2cypher/README.md`](../../text2cypher/README.md)) e o Ollama no ar, ou a `ANTHROPIC_API_KEY` no `compartilhado/.env` para o Claude. A validação usa também o CypherBench, que precisa ser instalado sem as dependências, porque ele fixa versões antigas do LangChain que conflitam com as do workflow:

```bash
pip install --no-deps "git+https://github.com/megagonlabs/cypherbench.git@4cc727d"
```

```bash
cd testes/avaliacao
python rodar_workflow.py qwen_rag                 # todas as perguntas
python rodar_workflow.py qwen_rag ed_basica       # só um eixo
python rodar_workflow.py qwen_rag ed_basica 5     # só uma pergunta
LIMITE_CUSTO=10 python rodar_workflow.py claude_rag   # Claude, com limite de US$ 10

python validar_resultados.py --pasta resultados1  # valida os cenários de resultados1/
python testar_comparacao.py                       # casos sintéticos das comparações
```

Cada pergunta é gravada assim que termina. Se a execução parar no meio, basta repetir o comando, e as perguntas que já estão no `resultados.csv` são puladas. Uma pergunta que dá erro (por exemplo, com o Ollama fora do ar) não é gravada e é refeita na execução seguinte.

Com o Claude, o script para quando o custo do cenário chega a `LIMITE_CUSTO` (US$ 20 por padrão). Sem a Camada A, o esquema é o mesmo em todas as perguntas e fica no cache do Claude por 5 minutos depois da última leitura, então convém rodar `claude_sem_rag` e `claude_sem_rag_vg` sem pausas longas. O `piloto_claude.py` roda uma pergunta só, para conferir a chave e o custo.

## O que é salvo por pergunta

O script roda o workflow com o `stream` do LangGraph no modo `updates`, que entrega o que cada nó devolveu. Assim ele lê o esquema montado, as consultas de cada tentativa e os valores da Camada B sem que o workflow precise mudar. Em `output/<cenario>/resultados.csv`:

| Grupo | Campos |
|-------|--------|
| identificação | `cenario`, `consulta`, `eixo`, `dificuldade` (de `perguntas/dificuldade.json`), `tipo_operacao` (de `perguntas/grupos.json`), `pergunta`, `modelo`, `flags` |
| resposta | `cypher_final`, `valida` (aprovada pelo CyVer e enviada ao banco), `erro_execucao`, `n_registros` |
| caminho | `caminho` (nós em ordem), `correcoes`, `tentativa_valida`, `fallback` (passou pelo `schema_retriever`), `valida_apos_fallback`, `bloqueio_repeticao`, `tentativas_repetidas`, `limpeza_bloco` (respostas com bloco de código) |
| erros do CyVer | `erros_cyver` (em todas as tentativas), `erros_cyver_frequentes` (os 3 códigos mais frequentes) |
| custo | `segundos`, `chamadas_llm`, `tokens_entrada`, `tokens_saida`; no Claude, também `tokens_cache_leitura`, `tokens_cache_escrita`, `custo_usd` e `custo_acumulado_usd` |
| Camada A | `n_propriedades_recuperadas`, `propriedades_gabarito`, `propriedades_faltando`, `gabarito_recuperado`, `gabarito_recuperado_fallback` |
| Camada B e exemplos | `nomes_camada_b` (valores inseridos no esquema), `exemplos_usados` (ids dos exemplos) |

O `detalhes.jsonl` tem os mesmos campos e mais os registros devolvidos, cada tentativa (nó, Cypher, erros do CyVer, se repete uma anterior, se foi bloqueada, se veio depois do fallback), as propriedades recuperadas pela Camada A e pelo fallback, o bloco da Camada B e o uso de cada chamada ao Claude.

## Validação

O `validar_resultados.py` executa as consultas de referência no Neo4j, numa sessão de leitura com limite de 300 s, e guarda os registros em `output/gabarito/registros.jsonl`. Uma consulta só é executada de novo se o Cypher dela mudar ou com `--refazer-gabarito`. Para cada pergunta, ele compara a consulta gerada com a de referência e grava `validacao.csv` na pasta do cenário. Juntando os cenários, grava `resumo_cenarios.csv`, com as métricas gerais, por dificuldade e por tipo de operação, e `erros_cyver.csv`, com os erros do CyVer mais frequentes de cada cenário.

### Acerto de execução (EX)

Antes da comparação, os números viram `float` arredondado em 2 casas, e as listas e os mapas viram tuplas ordenadas.

- **EX estrito:** a função `result_eq` do test-suite-sql-eval, importada do CypherBench. Os registros têm de ter o mesmo número de linhas e de colunas e coincidir como multiconjunto, com as colunas casadas por uma permutação qualquer, então os nomes e a ordem das colunas não contam.
- **Regra da ordem:** nas 15 perguntas cujo gabarito ordena o resultado (um `ORDER BY` depois do último `RETURN`), os valores da primeira chave do `ORDER BY` também têm de aparecer na mesma sequência em alguma coluna do resultado gerado. As linhas empatadas nessa chave podem vir em qualquer ordem. O `ORDER BY` dentro do `CALL { }` da `saude/26` não conta.
- **EX tolerante:** o mesmo, mas a consulta gerada pode ter colunas a mais, as colunas de identificação do gabarito (`municipio`, `distrito`, `subdistrito`, `bairro`, `codigo_setor` e as que começam com `id_` ou `nome_`) são opcionais, desde que ao menos uma fique, e as colunas de apoio podem faltar. As de apoio são as que a pergunta não pede, como um total intermediário ou o valor usado só no filtro. As que ela pede ficam em [`perguntas/colunas_essenciais.json`](../../perguntas/colunas_essenciais.json), marcadas a partir do texto das perguntas: uma coluna é essencial se a pergunta pede aquele valor ou ordena por ele.
- **Resultado vazio:** a consulta gerada não devolve nenhum registro, e a de referência devolve algum.

Uma consulta que não passou no CyVer ou deu erro ao executar conta como erro.

### Similaridade de subgrafo (PSJS)

A *provenance subgraph Jaccard similarity* do CypherBench dá crédito parcial a uma consulta que erra o resultado. A parte `MATCH ... WHERE` das duas consultas é reescrita pelo `get_ps_cypher` do CypherBench para devolver os nós que ela percorre no grafo, e a PSJS é a similaridade de Jaccard entre esses dois conjuntos de nós, de 0 a 1. Uma consulta que reproduz o caminho do gabarito tem PSJS alta mesmo que agregue de outro jeito.

As consultas reescritas são executadas pelo `validar_resultados.py`, e não pela função pronta do CypherBench, para que um erro ou um estouro de tempo (120 s) conte como "não calculada" (coluna `psjs` vazia), e não como 0. Uma consulta que não passou no CyVer conta 0, como no CypherBench. Os valores ficam em `psjs.jsonl`, na pasta do cenário, e só as consultas novas ou alteradas vão para o Neo4j.

### Tipo de erro

Para as perguntas que o modelo erra, o script diz de quem é a culpa:

- **recuperação:** alguma propriedade de que a consulta de referência precisa não estava no esquema que o modelo recebeu, então ele não tinha como acertar (culpa da Camada A);
- **formulação:** todas estavam no esquema, e o modelo errou ao usá-las (por exemplo, usou `v00002` no lugar de `v00006`).

Se o recuperador de esquema entrou em ação, vale o esquema que ele montou. Só entram as perguntas erradas também no EX tolerante: uma resposta certa que só não devolveu as colunas extras não é tratada como erro.

## Código reaproveitado

O EX e a PSJS são importados do CypherBench (`cypherbench/metrics/`, Apache 2.0): o `result_eq` e o `to_tuples`, que o CypherBench adapta do test-suite-sql-eval, e o `get_ps_cypher`. O resto é deste trabalho.

## Limitações

- **Empates no `LIMIT`:** em "os 20 setores com mais analfabetos", se o 20º e o 21º têm o mesmo número, o gabarito e o modelo podem escolher setores diferentes, e o EX conta erro, mesmo com as duas respostas certas.
- **PSJS e a convenção de saída:** o gabarito sempre passa por município e distrito, então percorre mais nós que uma resposta certa que vai direto ao que a pergunta pede, e a PSJS dessa resposta fica baixa (0,34 na `ed_basica/3`, que está certa).
- **Reescrita da PSJS:** o `get_ps_cypher` só entende consultas que começam com `MATCH` e separa as cláusulas procurando palavras no texto, sem um parser. Uma consulta que começa de outro jeito tem PSJS 0.

## Estrutura

```
avaliacao/
├── rodar_workflow.py          ← etapa 1: roda o workflow nas perguntas de um cenário
├── validar_resultados.py      ← etapa 2: EX, PSJS, tipo de erro e resumo
├── comparacao_resultados.py   ← normalização, EX tolerante e regra da ordem
├── testar_comparacao.py       ← casos sintéticos das comparações
├── piloto_claude.py           ← piloto do custo do Claude (uma pergunta)
├── resultados1/               ← resultados da avaliação, uma pasta por cenário
│   └── <cenario>/             ← resultados.csv, detalhes.jsonl, validacao.csv e psjs.jsonl
└── output/                    ← saída padrão dos scripts (não versionado)
    └── gabarito/registros.jsonl
```

## Referências

- Zhong, Yu e Klein, *Semantic Evaluation for Text-to-SQL with Distilled Test Suites*, EMNLP 2020 ([test-suite-sql-eval](https://github.com/taoyds/test-suite-sql-eval))
- Feng et al., *CypherBench: Towards Precise Retrieval over Full-scale Modern Knowledge Graphs in the LLM Era*, [arXiv:2412.18702](https://arxiv.org/abs/2412.18702) ([repositório](https://github.com/megagonlabs/cypherbench))
- Androna et al., *CyVerACT*, Information Processing and Management, 2026 ([repositório](https://gitlab.com/netmode/CyVerACT))
