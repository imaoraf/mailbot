"""
Email Bot — écoute les commandes Telegram et agit sur les emails.

Commandes disponibles (après avoir reçu un digest) :
  rep 1 ao_confirmer     → répond à l'email #1 avec le modèle "confirmation AO"
  rep 1 ao_refuser       → répond à l'email #1 avec le modèle "refus AO"
  rep 1 Texte libre...   → répond avec un texte libre
  lu 1 2 3               → marque les emails 1, 2, 3 comme lus
  sup 2                  → supprime l'email 2
  arch 3                 → archive l'email 3

Le bot retient les emails du dernier digest pendant 24h.

Dépendances : pip install requests  (déjà installé)
Lancement : python email_bot.py  (tourne en permanence)
"""

import imaplib
import smtplib
import email
import email.mime.multipart
import email.mime.text
import email.utils
import json
import os
import time
import requests
from datetime import datetime
from pathlib import Path
from email.header import decode_header

# ============================================================
# CONFIGURATION
# ============================================================

import os
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.environ.get("TELEGRAM_CHAT_ID", "")

COMPTES = {
    "Gmail (Milae)": {
        "imap_server": "imap.gmail.com",
        "imap_port":   993,
        "smtp_server": "smtp.gmail.com",
        "smtp_port":   587,
        "email":       "admin@milae.fr",
        "password":    "mnnzkxolojpjvsqh",
        "archive":     "[Gmail]/Tous les messages",
    },
    "Gandi (Palabres)": {
        "imap_server": "mail.gandi.net",
        "imap_port":   993,
        "smtp_server": "mail.gandi.net",
        "smtp_port":   587,
        "email":       "3615@palabres.fr",
        "password":    "#palabres2017",
        "archive":     "Archives",
    },
    "Yahoo (Perso)": {
        "imap_server": "imap.mail.yahoo.com",
        "imap_port":   993,
        "smtp_server": "smtp.mail.yahoo.com",
        "smtp_port":   587,
        "email":       "simon_varron@yahoo.fr",
        "password":    "mlivcedzobihjhcy",
        "archive":     "Archive",
    },
}

# Signatures HTML par boîte
SIGNATURES = {
    "Gandi (Palabres)": """<br><br>Cordialement,<br>
Simon VARRON | <span style="font-size: x-small;">Assistant administratif | 06.22.81.73.23</span><br>
PALABRES SCOP | <span style="font-size: x-small;">15 rue Moussorgski | 75018 Paris</span><br>
<span style="font-size: x-small;">
<a href="https://www.dropbox.com/scl/fi/oc8lzqrtsgbivn64y7pce/PALABRES_Selection-projets_2401.pdf?rlkey=bdzfqys29osktav5wd0hf5phg&e=1&dl=0">Portfolio</a> |
<a href="http://palabres.fr">Site web</a> |
<a href="https://www.instagram.com/palabres.scop/">Instagram</a> |
<a href="https://www.facebook.com/people/Palabres-Architectes/100063448880254/">Facebook</a> |
<a href="https://www.linkedin.com/company/palabres-architectes-ing%C3%A9nieurs/">Linkedin</a> |
<a href="https://linktr.ee/palabres">Linktree</a>
</span>""",

    "Gmail (Milae)": """<br><br>Cordialement,<br>
Simon VARRON<br>
<a href="http://www.milae.fr">MILAE</a>""",
}

# Modèles de réponse
MODELES = {
    "ao_confirmer": "Bonjour,\n\nNous vous confirmons notre participation à cette candidature.\n\nBien cordialement,",
    "ao_refuser":   "Bonjour,\n\nDésolé mais nous ne pouvons participer à cet AO avec vous.\n\nBien cordialement,",
}

# Fichier de cache des emails du dernier digest
CACHE_FILE = Path(__file__).parent / "email_bot_cache.json"
# Fichier de sauvegarde de l'offset Telegram (évite de rejouer les anciennes commandes au redémarrage)
OFFSET_FILE = Path(__file__).parent / "email_bot_offset.txt"

# ============================================================

def telegram_send(texte):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": texte})


def telegram_get_updates(offset=0):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates"
    try:
        r = requests.get(url, params={"timeout": 30, "offset": offset}, timeout=35)
        return r.json().get("result", [])
    except Exception:
        return []


def charger_cache():
    if CACHE_FILE.exists():
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def sauvegarder_cache(cache):
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def imap_connect(nom_boite):
    cfg = COMPTES[nom_boite]
    conn = imaplib.IMAP4_SSL(cfg["imap_server"], cfg["imap_port"])
    conn.login(cfg["email"], cfg["password"])
    return conn


def marquer_lu(nom_boite, uid):
    try:
        conn = imap_connect(nom_boite)
        conn.select("INBOX")
        conn.uid("store", uid, "+FLAGS", "\\Seen")
        conn.logout()
        return True
    except Exception as e:
        return str(e)


def supprimer(nom_boite, uid):
    try:
        conn = imap_connect(nom_boite)
        conn.select("INBOX")
        conn.uid("store", uid, "+FLAGS", "\\Deleted")
        conn.expunge()
        conn.logout()
        return True
    except Exception as e:
        return str(e)


def archiver(nom_boite, uid):
    try:
        cfg = COMPTES[nom_boite]
        conn = imap_connect(nom_boite)
        conn.select("INBOX")
        conn.create(cfg["archive"])
        conn.uid("copy", uid, cfg["archive"])
        conn.uid("store", uid, "+FLAGS", "\\Deleted")
        conn.expunge()
        conn.logout()
        return True
    except Exception as e:
        return str(e)


def repondre(nom_boite, em, corps_texte):
    """Envoie une réponse à l'email em depuis la boite nom_boite."""
    try:
        cfg = COMPTES[nom_boite]
        signature_html = SIGNATURES.get(nom_boite, "")

        # Construire le corps HTML
        corps_html = corps_texte.replace("\n", "<br>") + signature_html

        # Construire le message
        msg = email.mime.multipart.MIMEMultipart("alternative")
        msg["From"]       = cfg["email"]
        msg["To"]         = em.get("de", "")
        msg["Subject"]    = "Re: " + em.get("sujet", "")
        msg["Date"]       = email.utils.formatdate(localtime=True)
        msg["In-Reply-To"] = em.get("message_id", "")
        msg["References"]  = em.get("message_id", "")
        msg.attach(email.mime.text.MIMEText(corps_texte, "plain", "utf-8"))
        msg.attach(email.mime.text.MIMEText(corps_html,  "html",  "utf-8"))

        # Envoi SMTP
        with smtplib.SMTP(cfg["smtp_server"], cfg["smtp_port"]) as s:
            s.starttls()
            s.login(cfg["email"], cfg["password"])
            s.send_message(msg)

        return True
    except Exception as e:
        return str(e)


def traiter_commande(texte, cache):
    """Traite une commande Telegram et retourne un message de réponse."""
    parts = texte.strip().split(None, 2)
    if not parts:
        return "Commande non reconnue."

    cmd = parts[0].lower().strip()
    emails = cache.get("emails", [])

    # --- lu N [N ...] ---
    if cmd == "lu":
        indices = []
        for p in parts[1:]:
            for x in p.split():
                try:
                    indices.append(int(x))
                except ValueError:
                    pass
        if not indices:
            return "Usage : lu 1 2 3"
        msgs = []
        for i in indices:
            if 1 <= i <= len(emails):
                em = emails[i - 1]
                res = marquer_lu(em["boite"], em["uid"])
                msgs.append(f"#{i} lu" if res is True else f"#{i} erreur : {res}")
            else:
                msgs.append(f"#{i} introuvable")
        return "\n".join(msgs)

    # --- sup N [N ...] ---
    elif cmd == "sup":
        indices = []
        for p in parts[1:]:
            for x in p.split():
                try:
                    indices.append(int(x))
                except ValueError:
                    pass
        if not indices:
            return "Usage : sup 1 2 3"
        msgs = []
        for i in indices:
            if 1 <= i <= len(emails):
                em = emails[i - 1]
                res = supprimer(em["boite"], em["uid"])
                msgs.append(f"#{i} supprimé" if res is True else f"#{i} erreur : {res}")
            else:
                msgs.append(f"#{i} introuvable")
        return "\n".join(msgs)

    # --- arch N [N ...] ---
    elif cmd == "arch":
        indices = []
        for p in parts[1:]:
            for x in p.split():
                try:
                    indices.append(int(x))
                except ValueError:
                    pass
        if not indices:
            return "Usage : arch 1 2 3"
        msgs = []
        for i in indices:
            if 1 <= i <= len(emails):
                em = emails[i - 1]
                res = archiver(em["boite"], em["uid"])
                msgs.append(f"#{i} archivé" if res is True else f"#{i} erreur : {res}")
            else:
                msgs.append(f"#{i} introuvable")
        return "\n".join(msgs)

    # --- rep N modele_ou_texte ---
    elif cmd == "rep":
        if len(parts) < 3:
            return "Usage : rep N ao_confirmer | rep N ao_refuser | rep N Texte libre..."
        try:
            i = int(parts[1])
        except ValueError:
            return "Usage : rep N ..."
        if not (1 <= i <= len(emails)):
            return f"#{i} introuvable"

        corps = MODELES.get(parts[2], parts[2])
        em = emails[i - 1]
        res = repondre(em["boite"], em, corps)
        if res is True:
            return f"Réponse envoyée à {em.get('de', '?')} (email #{i})"
        return f"Erreur envoi : {res}"

    # --- aide ---
    elif cmd in ("aide", "help", "?"):
        return (
            "Commandes disponibles :\n"
            "  rep N ao_confirmer  → confirmer participation AO\n"
            "  rep N ao_refuser    → refuser participation AO\n"
            "  rep N Texte...      → réponse libre\n"
            "  lu 1 2 3            → marquer comme lu\n"
            "  sup N               → supprimer\n"
            "  arch N              → archiver\n"
        )

    return f"Commande inconnue : {cmd}\nTape 'aide' pour la liste des commandes."


def charger_offset():
    """Charge l'offset Telegram sauvegardé (évite de rejouer les anciennes commandes)."""
    try:
        if OFFSET_FILE.exists():
            return int(OFFSET_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        pass
    return None


def sauvegarder_offset(offset):
    """Sauvegarde l'offset Telegram sur disque."""
    try:
        OFFSET_FILE.write_text(str(offset), encoding="utf-8")
    except Exception:
        pass


def main():
    print(f"Email Bot démarré — {datetime.now().strftime('%d/%m/%Y %H:%M')}")
    print("En écoute des commandes Telegram...")

    # Charge l'offset sauvegardé, ou démarre depuis les messages les plus récents
    offset = charger_offset()
    if offset is None:
        # Premier démarrage : ignorer tous les messages existants en file d'attente
        print("  Premier démarrage — purge des messages en attente...")
        updates = telegram_get_updates(offset=0)
        if updates:
            offset = updates[-1]["update_id"] + 1
            sauvegarder_offset(offset)
            print(f"  {len(updates)} message(s) ignoré(s) (anciens)")
        else:
            offset = 0

    while True:
        updates = telegram_get_updates(offset)
        for upd in updates:
            offset = upd["update_id"] + 1
            sauvegarder_offset(offset)

            msg = upd.get("message", {})
            chat_id = str(msg.get("chat", {}).get("id", ""))
            texte   = msg.get("text", "").strip()

            # Ignorer les messages qui ne viennent pas du bon chat
            if chat_id != TELEGRAM_CHAT_ID:
                continue
            if not texte:
                continue

            print(f"[{datetime.now().strftime('%H:%M:%S')}] Commande : {texte}")
            cache = charger_cache()
            reponse = traiter_commande(texte, cache)
            telegram_send(reponse)

        time.sleep(2)


if __name__ == "__main__":
    import sys
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main()
