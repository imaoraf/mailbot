"""
Email Digest — résumé quotidien de tes 3 boîtes
Analyse via Ollama (local, gratuit) — fallback Claude API si Ollama absent
Envoie le résumé via Telegram

Dépendances : pip install requests  (déjà installé)
Ollama : https://ollama.com/download — puis : ollama pull mistral
"""

import imaplib
import email
from email.header import decode_header
from datetime import datetime
import requests

# ============================================================
# CONFIGURATION
# ============================================================

COMPTES = [
    {
        "nom": "Gmail (Milae)",
        "imap_server": "imap.gmail.com",
        "imap_port": 993,
        "email": "admin@milae.fr",
        "password": "mnnzkxolojpjvsqh",
    },
    {
        "nom": "Gandi (Palabres)",
        "imap_server": "mail.gandi.net",
        "imap_port": 993,
        "email": "3615@palabres.fr",
        "password": "#palabres2017",
    },
    {
        "nom": "Yahoo (Perso)",
        "imap_server": "imap.mail.yahoo.com",
        "imap_port": 993,
        "email": "simon_varron@yahoo.fr",
        "password": "mlivcedzobihjhcy",
    },
]

# Ollama (local, gratuit) — modèle à télécharger via : ollama pull mistral
OLLAMA_MODEL = "tinyllama"  # non utilisé — trop lent sans GPU
OLLAMA_URL   = "http://localhost:11434/api/generate"

# Claude API — fallback si Ollama non lancé
import os
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = "claude-haiku-4-5-20251001"

# Telegram
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")

# Nombre max d'emails à récupérer par boîte
MAX_EMAILS_PAR_BOITE = 30

# ============================================================
# RÈGLES PERSONNELLES — modifie librement
# ============================================================

REGLES_PERSO = """
CONTEXTE :
- Simon Varron, architecte, travaille pour Milae (admin@milae.fr) et Palabres (3615@palabres.fr)
- simon_varron@yahoo.fr = adresse personnelle

RÈGLES BOITE PALABRES (3615@palabres.fr) :
Ne me concerne QUE si l'une de ces conditions est remplie :
1. Le sujet contient "@Simon"
2. C'est une réponse à un mail envoyé par Simon (sujet commence par "Re:" ou "RE:")
3. Le mail concerne une candidature à un appel d'offre (mots-clés : candidature, appel d'offre, marché, DCE, remise, dépôt, offre)
4. L'expéditeur est Pascal Brunet ou Albert Hassan ET le mail m'est destiné en direct (pas juste en CC) ET concerne des candidatures ou des factures
Tous les autres mails Palabres -> IGNORER, ne pas mentionner dans "CE QUI ME CONCERNE"

RÈGLES BOITE GMAIL MILAE (admin@milae.fr) :
- Emails de clients, maîtres d'ouvrage, bureaux d'études, entreprises de construction -> important
- Emails relatifs aux candidatures, appels d'offres, marchés publics -> important
- Demandes de devis, contrats, avenants -> important
- Emails de cotraitants -> important

RÈGLES GLOBALES (toutes boites) :
- newsletters, no-reply, notifications automatiques, alertes de plateformes -> IGNORER
- spams, publicités, offres commerciales -> IGNORER
- emails de suivi de colis, confirmations de commande -> IGNORER
- notifications de réseaux sociaux -> IGNORER
Ces emails ne doivent apparaître nulle part dans le résumé, même pas dans "RECU AUJOURD'HUI"

MOTS-CLÉS URGENTS (toutes boites) :
- "urgent", "deadline", "date limite", "remise", "dépôt", "réponse avant", "relance"
- "DC1", "DC2", "acte d'engagement", "candidature", "offre"
"""

# ============================================================


def decoder_texte(valeur, encodage=None):
    if isinstance(valeur, bytes):
        encodage = encodage or "utf-8"
        try:
            return valeur.decode(encodage, errors="replace")
        except Exception:
            return valeur.decode("latin-1", errors="replace")
    return valeur or ""


def decoder_header(header_value):
    if not header_value:
        return ""
    parties = decode_header(header_value)
    resultat = []
    for partie, encodage in parties:
        resultat.append(decoder_texte(partie, encodage))
    return "".join(resultat)


def extraire_corps(message):
    corps = ""
    if message.is_multipart():
        for partie in message.walk():
            content_type = partie.get_content_type()
            disposition = str(partie.get("Content-Disposition", ""))
            if content_type == "text/plain" and "attachment" not in disposition:
                payload = partie.get_payload(decode=True)
                if payload:
                    charset = partie.get_content_charset() or "utf-8"
                    corps = payload.decode(charset, errors="replace")
                    break
    else:
        payload = message.get_payload(decode=True)
        if payload:
            charset = message.get_content_charset() or "utf-8"
            corps = payload.decode(charset, errors="replace")
    return corps[:1500]


def recuperer_emails_aujourd_hui(compte):
    emails = []
    try:
        print(f"  Connexion a {compte['nom']}...")
        conn = imaplib.IMAP4_SSL(compte["imap_server"], compte["imap_port"])
        conn.login(compte["email"], compte["password"])
        conn.select("INBOX")

        aujourd_hui = datetime.now().strftime("%d-%b-%Y")

        # Emails du jour
        _, ids_jour = conn.uid("search", None, f'(SINCE "{aujourd_hui}")')
        ids_jour_set = set(ids_jour[0].split())

        # Tous les non-lus (quelle que soit la date)
        _, ids_nonlus = conn.uid("search", None, "UNSEEN")
        ids_nonlus_set = set(ids_nonlus[0].split())

        # Union des deux, triés
        ids_set = ids_jour_set | ids_nonlus_set
        ids_liste = sorted(ids_set, key=lambda x: int(x))

        nb_jour = len(ids_jour_set)
        nb_nonlus_anciens = len(ids_nonlus_set - ids_jour_set)
        print(f"  {nb_jour} email(s) du jour + {nb_nonlus_anciens} non-lu(s) ancien(s) dans {compte['nom']}")

        for uid in reversed(ids_liste[-MAX_EMAILS_PAR_BOITE:] if len(ids_liste) > MAX_EMAILS_PAR_BOITE else ids_liste):
            # Vérifie si l'email était non-lu AVANT le fetch
            _, flags_data = conn.uid("fetch", uid, "(FLAGS)")
            was_unseen = b"\\Seen" not in (flags_data[0] if flags_data and flags_data[0] else b"")

            _, data = conn.uid("fetch", uid, "(BODY.PEEK[])")
            msg = email.message_from_bytes(data[0][1])

            # Certains serveurs (Yahoo) ignorent PEEK et marquent quand même comme lu
            # On restaure l'état original si l'email était non-lu
            if was_unseen:
                conn.uid("store", uid, "-FLAGS", "\\Seen")

            sujet = decoder_header(msg.get("Subject", "(sans sujet)"))
            expediteur = decoder_header(msg.get("From", "inconnu"))
            destinataires = decoder_header(msg.get("To", ""))
            cc = decoder_header(msg.get("Cc", ""))
            date_str = msg.get("Date", "")
            corps = extraire_corps(msg)
            message_id = msg.get("Message-ID", "")

            emails.append({
                "boite": compte["nom"],
                "uid": uid.decode() if isinstance(uid, bytes) else str(uid),
                "sujet": sujet,
                "de": expediteur,
                "a": destinataires,
                "cc": cc,
                "date": date_str,
                "corps": corps,
                "message_id": message_id,
            })

        conn.logout()

    except Exception as e:
        print(f"  ERREUR {compte['nom']} : {e}")
        emails.append({
            "boite": compte["nom"],
            "sujet": f"ERREUR DE CONNEXION : {e}",
            "de": "", "a": "", "cc": "", "date": "", "corps": "",
        })

    return emails


def formater_emails_pour_ia(tous_les_emails):
    if not tous_les_emails:
        return "Aucun email recu aujourd'hui."

    lignes = []
    for i, em in enumerate(tous_les_emails, 1):
        lignes.append(f"""--- Email #{i} ---
Boite : {em['boite']}
De : {em['de']}
A : {em['a']}
CC : {em['cc']}
Sujet : {em['sujet']}
Date : {em['date']}
Contenu (extrait) : {em['corps'][:500]}
""")
    return "\n".join(lignes)


def _construire_prompt(texte_emails):
    return f"""Tu es un assistant personnel qui analyses des emails pour Simon Varron, architecte.

REGLES PERSONNELLES :
{REGLES_PERSO}

Emails recus aujourd'hui ({datetime.now().strftime('%d/%m/%Y')}) :

{texte_emails}

Genere un resume en texte brut (sans Markdown, sans symboles speciaux) avec ces 4 sections :

=== RECU AUJOURD'HUI ===
Liste TOUS les emails recus avec leur numero (#1, #2, #3...) dans l'ordre, groupes par boite.
Format : #N - Expediteur : Sujet
Inclure ABSOLUMENT tous les emails, meme les newsletters et spams (pour permettre de les supprimer par numero).

=== CE QUI ME CONCERNE ===
Parmi les emails listes ci-dessus, uniquement ceux importants selon les regles. Utiliser les memes numeros (#N).

=== ACTIONS A FAIRE ===
Liste concrete des reponses ou actions requises, avec le numero de l'email concerne.

=== URGENT ===
Emails urgents ou avec delai, avec leur numero.

Si une section est vide : "Rien pour l'instant."
"""


def analyser_avec_ollama(texte_emails):
    """Analyse via Ollama local (gratuit). Retourne None si Ollama non disponible."""
    print("  Analyse Ollama en cours (local)...")
    try:
        resp = requests.post(OLLAMA_URL, json={
            "model": OLLAMA_MODEL,
            "prompt": _construire_prompt(texte_emails),
            "stream": False,
        }, timeout=180)
        resp.raise_for_status()
        return resp.json()["response"]
    except requests.exceptions.ConnectionError:
        print("  Ollama non disponible (non installe ou non lance).")
        return None
    except Exception as e:
        print(f"  Erreur Ollama : {e}")
        return None


def analyser_avec_claude(texte_emails):
    """Fallback Claude API (payant, ~0.001 EUR/appel)."""
    print("  Fallback Claude API (Haiku)...")
    try:
        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": ANTHROPIC_API_KEY,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": CLAUDE_MODEL,
                "max_tokens": 1500,
                "messages": [{"role": "user", "content": _construire_prompt(texte_emails)}],
            },
            timeout=60,
        )
        resp.raise_for_status()
        return resp.json()["content"][0]["text"]
    except Exception as e:
        return f"Erreur analyse : {e}"


def analyser(texte_emails):
    """Claude Haiku (Ollama désactivé — pas de GPU sur cette machine)."""
    return analyser_avec_claude(texte_emails)


def envoyer_telegram(texte):
    print("  Envoi Telegram...")
    # Telegram limite à 4096 caractères par message
    chunks = [texte[i:i+4000] for i in range(0, len(texte), 4000)]

    for i, chunk in enumerate(chunks):
        if i == 0:
            message = f"Email Digest du {datetime.now().strftime('%d/%m/%Y a %H:%M')}\n\n{chunk}"
        else:
            message = chunk

        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        payload = {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            # pas de parse_mode pour eviter les erreurs Markdown
        }
        resp = requests.post(url, json=payload)
        if resp.status_code != 200:
            print(f"  ERREUR Telegram : {resp.text}")
        else:
            print(f"  Message envoye ({i+1}/{len(chunks)})")


def sauvegarder_cache(emails):
    """Sauvegarde les emails dans le cache pour email_bot.py."""
    import json
    from pathlib import Path
    cache_file = Path(__file__).parent / "email_bot_cache.json"
    cache_file.write_text(
        json.dumps({"emails": emails, "date": datetime.now().isoformat()},
                   ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def main():
    print(f"\n{'='*50}")
    print(f"  Email Digest - {datetime.now().strftime('%d/%m/%Y %H:%M')}")
    print(f"{'='*50}\n")

    tous_les_emails = []
    for compte in COMPTES:
        emails = recuperer_emails_aujourd_hui(compte)
        tous_les_emails.extend(emails)

    print(f"\n  Total : {len(tous_les_emails)} email(s) recupere(s)\n")

    # Sauvegarde pour email_bot.py (commandes rep/lu/sup/arch)
    sauvegarder_cache(tous_les_emails)

    texte_brut = formater_emails_pour_ia(tous_les_emails)
    analyse = analyser(texte_brut)

    print("\n" + "="*50)
    print(analyse)
    print("="*50 + "\n")

    envoyer_telegram(analyse)

    print("  Termine\n")


if __name__ == "__main__":
    import sys
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
