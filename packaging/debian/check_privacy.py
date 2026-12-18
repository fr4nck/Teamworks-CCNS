#!/usr/bin/env python3
"""Contrôle conservateur des données sensibles du paquet Debian Teamworks-CCNS.

Ne publie jamais les valeurs détectées. Un résultat OK n'est pas un audit
humain de chaque ressource ou des dépendances téléchargées depuis PyPI.
"""

import argparse
import ast
import hashlib
import base64
import csv
import re
import subprocess
import sys
import tempfile
from pathlib import Path


APP = "opt/teamworks-ccns/app/"
VENDOR = "opt/teamworks-ccns/vendor/"
ONLY_FILES = {
    "usr/bin/teamworks-ccns",
    "usr/share/applications/teamworks-ccns.desktop",
    "usr/share/pixmaps/teamworks-ccns.png",
    "DEBIAN/control",
}
SOURCES = ("teamworks/", "application/", "domain/", "infrastructure/")
REQUIRED = {
    APP + "VERSION",
    APP + "teamworks/Teamworks.py",
    "usr/bin/teamworks-ccns",
    "usr/share/applications/teamworks-ccns.desktop",
    "usr/share/pixmaps/teamworks-ccns.png",
    "DEBIAN/control",
}
DANGEROUS_SUFFIXES = (
    ".db", ".db3", ".sqlite", ".sqlite3", ".sql", ".dump",
    ".bak", ".backup", ".old", ".swp", ".log",
    ".csv", ".xlsx", ".xls", ".ods", ".odt", ".docx", ".pptx", ".pdf",
    ".eml", ".msg", ".mbox", ".pst", ".ics", ".sqlite-wal", ".sqlite-shm",
    ".p12", ".pfx", ".pem", ".key", ".kdbx", ".ovpn",
    ".zip", ".7z", ".rar", ".tar", ".tar.gz", ".tar.xz", ".tgz",
)
DANGEROUS_NAMES = {
    "id_rsa", "id_ed25519", "id_ecdsa",
    ".env", ".netrc", ".pgpass", "credentials.json",
    "secrets.json", "secrets.yaml", "secrets.yml", "my.cnf",
}
DANGEROUS_DIRS = {
    ".ssh", ".config", ".venv", "venv", "__pycache__",
    "backups", "backup", "sauvegardes", "dumps", "logs",
    "exports", "private", "secrets", "data_personnelles",
}
TEXT_SUFFIXES = {
    ".py", ".pyi", ".sh", ".js", ".ts", ".html", ".css",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".txt", ".md", ".rst", ".xml", ".desktop", ".conf",
}
SECRET_PATTERNS = (
    ("clé privée", re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----|-----BEGIN PGP PRIVATE KEY BLOCK-----")),
    ("jeton de service", re.compile(
        rb"\b(?:ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|"
        rb"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{20,})\b"
    )),
    ("secret littéral", re.compile(
        rb"(?i)\b(?:password|passwd|passphrase|client_secret|api_key|"
        rb"access_token|auth_token|db_password|smtp_password|private_key)"
        rb"\b\s*[:=]\s*['\"][^\r\n'\"]{6,}['\"]"
    )),
)
# Évite les faux positifs sur les modèles de fonctions et la documentation
# du code métier ; un doute est un blocage, jamais une exclusion automatique.



# Ressources historiques examinees.
# Toute modification impose une nouvelle revue.
APPROVED_RESOURCES = {'opt/teamworks-ccns/app/teamworks/Static/Databases/Villes.db3': 'c05c95bb57e529ac4043f78f4633baa1c1e16a1f8c62daef015f762a24741da2', 'opt/teamworks-ccns/app/teamworks/Static/Documents/Autorisation parentale mineurs - Exemple.odt': 'aa3d79d17972eec4a79caec26ecc28646b7e6a698beacf492d632efb7d539cd8', 'opt/teamworks-ccns/app/teamworks/Static/Documents/Certificat de travail - Exemple.odt': 'd76184996b57bb1d009b1b41f024757859709f877f0502e2d5f65e900719f5ec', "opt/teamworks-ccns/app/teamworks/Static/Documents/Confirmation d'embauche - Exemple.odt": '22f64d3f2645948c704003b7c50b20dea63e5d92f0994af789ac1c6044c1b23e', "opt/teamworks-ccns/app/teamworks/Static/Documents/Contrat d'engagement éducatif - Exemple.odt": '5c9135da0c6ad234f068cd02894e840f6154135323ef31e5da0e75b9954509b9', 'opt/teamworks-ccns/app/teamworks/Static/Documents/Contrat à durée déterminée - Exemple.odt': '4208623da622dbd80eb5f2b29aa7f4511e385f47ca3714523cc161d0e64febe8', 'opt/teamworks-ccns/app/teamworks/Static/Documents/Fiche candidature animateur - Exemple.odt': '91d72873a24a4fbc87be61c1bb5fdbc54af9e44ba725f97c659f73a358b945e9', 'opt/teamworks-ccns/app/teamworks/Static/Documents/Fiche renseignements salarié - Exemple.odt': 'f87405eb145bfaea8ac88fd40b9be8b01bb874a558ff32d8b107f6ca1f0a0537', 'opt/teamworks-ccns/app/teamworks/Static/Documents/Invitation réunion - Exemple.odt': '8776df966382b308fe3bb45191e5a4ff8d1977ca968173d4b0cd9377f5ce2c8c', 'opt/teamworks-ccns/app/teamworks/Static/Documents/Lettre de refus - Exemple.odt': 'd7b251c747a78626c9081a95b377ba017c50b5b10afee997f7ce10a7d8ebff46'}

def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _symbolic_secret(data, match, rel):
    if rel != APP + "domain/hr_connections/secrets.py":
        return False

    line = data[:match.start()].count(b"\n") + 1

    try:
        tree = ast.parse(data)
    except SyntaxError:
        return False

    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if node.name != "SecretKind":
            continue

        for child in node.body:
            if not isinstance(child, ast.Assign):
                continue
            if child.lineno != line:
                continue
            if len(child.targets) != 1:
                continue

            target = child.targets[0]
            value = child.value

            if (
                isinstance(target, ast.Name)
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
                and target.id.lower() == value.value
                and value.value in {
                    "password", "passwd", "passphrase",
                    "client_secret", "api_key",
                    "access_token", "auth_token",
                    "db_password", "smtp_password",
                    "private_key"
                }
            ):
                return True

    return False


def _mysql_native_library(path, rel, dossier):
    prefix = VENDOR + "mysql/vendor/private/"

    if not rel.startswith(prefix):
        return False

    if not re.fullmatch(
        r"(?:sasl2/)?lib[A-Za-z0-9_+-]+\.so(?:\.[0-9]+)*",
        rel[len(prefix):]
    ):
        return False

    data = path.read_bytes()

    if not data.startswith(b"\x7fELF"):
        return False

    vendor = dossier / VENDOR

    records = list(vendor.glob(
        "mysql_connector_python-9.5.0.dist-info/RECORD"
    ))

    if len(records) != 1:
        return False

    expected_path = rel[len(VENDOR):]

    actual = base64.urlsafe_b64encode(
        hashlib.sha256(data).digest()
    ).decode("ascii").rstrip("=")

    with records[0].open(
        encoding="utf-8", newline=""
    ) as stream:
        for row in csv.reader(stream):
            if len(row) != 3:
                continue

            if row[0] == expected_path:
                return (
                    row[1] == "sha256=" + actual
                    and row[2] == str(len(data))
                )

    return False


def _autorise(rel):
    if rel in ONLY_FILES:
        return True
    if rel.startswith(VENDOR):
        return True
    if rel.startswith(APP):
        suffixe = rel[len(APP):]
        return suffixe == "VERSION" or suffixe.startswith(SOURCES)
    return False


def _risque_nom(rel):
    parts = [s.lower() for s in Path(rel).parts]
    nom = parts[-1]
    if any(p in DANGEROUS_DIRS for p in parts[:-1]):
        return "répertoire de données personnelles/configuration"
    if (nom in DANGEROUS_NAMES or nom.startswith(".env.")
            or nom.endswith("~")
            or any(nom.endswith(s) for s in DANGEROUS_SUFFIXES)):
        return "nom ou extension de fichier sensible"
    return None


def examiner(dossier):
    dossier = Path(dossier)
    erreurs = []
    fichiers = set()
    nombre = 0
    for p in dossier.rglob("*"):
        if p.is_dir() and not p.is_symlink():
            continue
        rel = p.relative_to(dossier).as_posix()
        fichiers.add(rel)
        nombre += 1
        if p.is_symlink():
            erreurs.append((rel, "lien symbolique non contrôlé"))
            continue
        if not p.is_file() or not _autorise(rel):
            erreurs.append((rel, "fichier extérieur à la liste blanche"))
            continue
        if rel in APPROVED_RESOURCES:
            if _sha256(p) != APPROVED_RESOURCES[rel]:
                erreurs.append((rel, "ressource historique modifiee"))
            continue

        risque = _risque_nom(rel)
        if risque:
            if _mysql_native_library(p, rel, dossier):
                continue
            erreurs.append((rel, risque))
            continue
        # Les dépendances PyPI sont des paquets tiers publics : on y contrôle
        # les noms à risque, mais pas les exemples de code qu'elles embarquent.
        if rel.startswith(VENDOR):
            continue
        if p.suffix.lower() not in TEXT_SUFFIXES and p.name != "VERSION":
            continue
        donnees = p.read_bytes()
        if len(donnees) > 4 * 1024 * 1024:
            erreurs.append((rel, "texte de taille excessive, revue requise"))
            continue
        for motif_nom, motif in SECRET_PATTERNS:
            for match in motif.finditer(donnees):
                if (
                    motif_nom == "secret littéral"
                    and _symbolic_secret(donnees, match, rel)
                ):
                    continue
                erreurs.append((rel, motif_nom))
    for rel in sorted(REQUIRED - fichiers):
        erreurs.append((rel, "fichier attendu absent"))

    if erreurs:
        for rel, raison in sorted(set(erreurs)):
            print("REFUS:", rel, "-", raison, file=sys.stderr)
        print("CONFIDENTIALITE=ECHEC (valeurs non affichées)", file=sys.stderr)
        return 1
    print("CONFIDENTIALITE=PASS_CONTROLES_AUTOMATIQUES")
    print("FICHIERS_CONTROLES=", nombre)
    return 0


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--stage", type=Path, help="arborescence du paquet avant dpkg-deb")
    group.add_argument("--deb", type=Path, help="archive .deb à contrôler")
    args = parser.parse_args()
    if args.stage:
        return examiner(args.stage)
    if not args.deb.is_file():
        parser.error("paquet introuvable")
    with tempfile.TemporaryDirectory(prefix="teamworks-deb-audit-") as tmp:
        subprocess.run(["dpkg-deb", "--extract", str(args.deb), tmp], check=True)
        subprocess.run(
            ["dpkg-deb", "--control", str(args.deb), str(Path(tmp) / "DEBIAN")],
            check=True,
        )
        return examiner(tmp)


if __name__ == "__main__":
    raise SystemExit(main())
