# KBOT Mobil — SLICE-MB01-01

Aplicație web instalabilă la `/kbot-mobil/` pe același domeniu HTTPS ca portalul KBOT. La conectarea cu parola, aplicația poate reutiliza confirmarea codului de e-mail pe același telefon timp de o oră de la validare, inclusiv după închiderea aplicației. O conectare ulterioară cu parola nu prelungește acest interval.

După intrarea cu parola, opțiunea «Activează accesul cu amprentă sau Face ID» se află în «Cont și notificări». Telefonul confirmă accesul cu metoda de deblocare disponibilă. La conectările următoare, cheia de acces deschide o sesiune pentru KBOT Mobil, fără parola KBOT sau codul de e-mail. Schimbarea sau resetarea parolei invalidează cheile, sesiunile și abonamentele asociate versiunii anterioare a contului.

Lista prezintă DDF-urile care așteaptă semnătura contului. Folosește unitățile și rolurile actuale, fluxul DDF și lista istorică a directorului. Documentele vechi păstrează data înregistrării sau data documentului când acestea sunt disponibile. Rolul autorului este înregistrat pentru reviziile noi create în KBOT după activarea tabelei din unitate.

## Pregătirea pe server

1. Publică pachetul `KbotMobil`, înregistrarea sa în `main.py` și modificările DDF și jurnal asociate. Pachetul trebuie să se afle lângă `main.py`, pe server în `/root/AVACONT`. Servește rutele `/kbot-mobil/` și `/api/kbot-mobil/` prin Flask, pe domeniul portalului KBOT. Imaginile de 64 și 512 px sunt cele existente din `/static/site/img/art/`.
2. Execută manual fișierul [SQL pentru AVACONT_COMUN](sql/SLICE-MB01-01-comun.sql) pentru cheile de acces și notificări și [SQL pentru unitate](sql/SLICE-MB01-01-unitate.sql) în fiecare bază unde se înregistrează autorii DDF. Aplicația nu creează tabele. Lista cu parolă rămâne disponibilă înaintea activării cheilor și a notificărilor.
3. Instalează dependențele din `KbotMobil/requirements.txt` în mediul virtual al serverului și folosește un fișier de mediu protejat, de exemplu `/etc/kbot-mobil.env` cu permisiuni `0600`. Adaugă-l ca `EnvironmentFile` în configurarea serviciului web `avacont.service` și folosește-l și pentru serviciul de notificări. Setează `KBOT_MOBIL_ORIGIN` la originea HTTPS exactă folosită de telefoane, de exemplu `https://k-bot.ro`.
4. Generează și păstrează o pereche VAPID pentru această instalare. Setează `KBOT_MOBIL_VAPID_PUBLIC` la cheia publică P-256 necomprimată în format base64url, fără `=`, `KBOT_MOBIL_VAPID_PRIVATE_FILE` la calea absolută a cheii private PEM și `KBOT_MOBIL_VAPID_CONTACT` la adresa de contact în forma `mailto:`. Cheia privată rămâne pe server, în afara rădăcinii web și a repository-ului. Schimbarea cheii VAPID cere reactivarea notificărilor pe telefoane.
5. Instalează manual unitățile din `deploy/` în systemd, adaptează căile dacă instanța folosește alte directoare, reîncarcă definițiile și activează `kbot-mobil-push.timer`. Fișierele `.service` și `.timer` se livrează separat de publicarea standard KBOTADMIN. Serviciul verifică documentele conturilor abonate la aproximativ un minut. Ieșirile de eroare apar în jurnalul `kbot-mobil-push.service`.

## Comportamentul notificărilor

Fiecare cont primește notificări pe ultimul telefon pe care le-a activat. Activarea sau reactivarea păstrează abonamentul acelui telefon și elimină abonamentele vechi ale aceluiași cont, inclusiv după reinstalare. Telefonul poate primi notificări când aplicația este închisă și după expirarea sesiunii. Deconectarea explicită oprește notificările pe acel telefon.

La activare, abonamentul memorează documentele care așteaptă deja. Verificarea periodică anunță documentele care apar ulterior în listă sau care ajung la o etapă de semnare nouă pentru acel cont. Poate reuni mai multe documente într-o singură alertă. O atribuire care începe și se încheie între două verificări poate să nu genereze o alertă. O unitate temporar indisponibilă păstrează ultima stare confirmată. Livrările eșuate sunt reîncercate cu pauză progresivă. Abonamentele expirate sunt eliminate.

În browser, butonul «Instalează KBOT Mobil» apare deasupra listei după autentificarea cu contul KBOT, parola și confirmarea codului de e-mail. Pe Android, apăsarea butonului deschide dialogul de instalare când Chrome îl pune la dispoziție. Pe iPhone, butonul afișează pașii pentru adăugarea aplicației pe ecranul principal din Safari. Pe iPhone cu iOS 16.4 sau mai nou, deschide pictograma instalată și activează «Primește notificări pe acest telefon». Sistemul cere permisiunea. Mesajul afișat pe telefon este generic și deschide lista autentificată.
