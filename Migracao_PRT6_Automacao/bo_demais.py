import re

input_file = "futere.txt"
output_file = "futere_formatado.txt"

def limpar_linha(linha):
    return re.sub(r'\s+', ' ', linha.strip())

with open(input_file, "r", encoding="utf-8") as f:
    linhas = f.readlines()

resultado = []
buffer = ""

for linha in linhas:
    linha = linha.rstrip("\n")

    if not linha.strip():
        continue

    if linha.startswith("XConnect") or linha.startswith("Group"):
        continue

    if set(linha.strip()) == {"-"}:
        continue

    linha_limpa = limpar_linha(linha)

    if not buffer:
        buffer = linha_limpa
    else:
        buffer += " " + linha_limpa

    if len(re.findall(r'\bUP\b', buffer)) >= 3:
        partes = buffer.split(" ")
        linha_csv = ",".join(partes)
        resultado.append(linha_csv)
        buffer = ""

if buffer:
    partes = buffer.split(" ")
    linha_csv = ",".join(partes)
    resultado.append(linha_csv)

with open(output_file, "w", encoding="utf-8") as f:
    f.write("\n".join(resultado))

print(f"Ficheiro gerado: {output_file}")