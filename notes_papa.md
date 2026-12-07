# Travailler sur NautiBook

## Ouvrir VSCode

VSCode s'ouvre automatiquement avec un terminal ouvert. Dans ce terminal, il est important que le prompt (ligne avec ton nom d'utilisateur) commence par la mention "(.venv)"
Si ce n'est pas le cas, il faut taper la commande suivante:
`source .venv/bin/activate`

Tu as alors activé l'environnement qui te permet de faire tourner le serveur.

Pour lancer le serveur, il suffit de taper la commande `./run.sh` dans le terminal.
Si il y a une erreur, tu la verras dans ce terminal.

Pour ouvrir la version virtuelle: http://localhost:8000

Pour **relancer** le serveur, il faut d'abord l'arreter avec <CTRL-C>, et retaper la commande `./run.sh`
Normalement il n'y a pas besoin de redémarrer le serveur, il integre les modifications a la volée.

# Le Raspberry Pi du bord

**Le mot de passe du Pi** (utilisateur `pi`, choisi à l'installation du système) doit
être noté et gardé à bord avec le code de secours de l'Amiral : c'est lui qui permet,
en dernier recours, de réinitialiser l'Amiral (voir plus bas).

Le Pi fait tourner NautiBook en permanence via `nautibook.service`, sur la branche
`production`. Contrairement au serveur de test, il n'a pas `--reload` : un changement
n'est pris en compte qu'au redémarrage du service. Pour une mise à jour poussée sur
`production`, ce redémarrage est automatique (voir ci-dessous). Il ne faut le faire à
la main (`sudo systemctl restart nautibook`) qu'après avoir modifié un fichier
directement sur le Pi — ce qui est à éviter, la mise à jour suivante l'écrasant.

## Mise à jour automatique

`nautibook-update.timer` regarde toutes les 5 minutes si la branche `production` a
bougé sur GitHub. Si oui, `deploy.sh` récupère le changement et redémarre le
service ; sinon il ne fait rien. Donc **pousser sur `production` suffit** : dans
les cinq minutes qui suivent, le bateau est à jour.

Sans réseau (au large), le contrôle échoue sans bruit et reprend au retour de la
couverture. Si un changement empêche l'app de démarrer, `deploy.sh` revient tout
seul à la version précédente et ne réessaie pas ce commit-là — le bord n'est
jamais laissé sans journal.

À installer une seule fois, sur le Pi :

```bash
# Le Pi suit production, et non main
cd /home/pi/NautiBook
git fetch origin && git checkout production

# Autoriser l'utilisateur pi à redémarrer ce seul service, sans mot de passe.
# Les deux chemins sont listés parce que sudo compare le chemin exact, et que
# systemctl est en /usr/bin ou en /bin selon la version du système.
echo 'pi ALL=(root) NOPASSWD: /usr/bin/systemctl restart nautibook, /bin/systemctl restart nautibook' \
    | sudo tee /etc/sudoers.d/nautibook
sudo chmod 440 /etc/sudoers.d/nautibook
sudo visudo -c -f /etc/sudoers.d/nautibook   # doit répondre « parsed OK »

# Installer le timer et sa tâche
sudo cp nautibook-update.service nautibook-update.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nautibook-update.timer
```

Pour voir ce que ça fait :

```bash
systemctl list-timers nautibook-update.timer   # prochain passage
journalctl -u nautibook-update -n 30           # ce qu'il a trouvé
sudo systemctl start nautibook-update.service  # forcer un contrôle tout de suite
```

## Wifi : garder le Pi en ligne

Deux réglages, pour que le Pi ne disparaisse pas du wifi du bord :

- **pas de mise en veille du wifi** (`wifi-powersave-off.conf`) : sur un Pi, la
  puce wifi endormie ne se réveille pas toujours ;
- **un chien de garde** (`wifi-watchdog.sh`, toutes les deux minutes) : si le Pi ne
  joint plus le routeur, il relance son wifi ; au bout de 6 minutes sans réseau,
  il redémarre. Jamais dans l'heure qui suit un démarrage, ni plus d'une fois
  toutes les six heures : un routeur éteint au port ne fait pas redémarrer le Pi
  en boucle.

À installer une seule fois, sur le Pi (après une mise à jour qui a apporté ces
fichiers) :

```bash
cd /home/pi/NautiBook
sudo cp wifi-powersave-off.conf /etc/NetworkManager/conf.d/
sudo cp wifi-watchdog.service wifi-watchdog.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wifi-watchdog.timer
sudo systemctl reload NetworkManager      # prend en compte la veille coupée
iw dev wlan0 get power_save               # doit répondre « Power save: off »
```

Pour voir ce qu'il fait :

```bash
journalctl -u wifi-watchdog -n 30         # ses interventions (rien tant que tout va bien)
```

## Synchronisation des bases de données

Pour télécharger le fichier `logbook.db` depuis le Pi (qui doit etre sur le meme réseau local):
```bash
./copy_db.sh
```

# Comptes et rangs

Sans compte, on consulte NautiBook librement (rang **Mousse**), mais on ne peut rien
enregistrer. Pour modifier quoi que ce soit, il faut se connecter : icône du
bonhomme, en haut à droite.

Rangs : **Amiral** (un seul), **Capitaine**, **Matelot**, et **Mousse** pour qui n'a
pas de compte. L'Amiral attribue les rangs depuis la fiche de chaque équipier, sous
sa photo ; donner un rang à un Mousse lui crée son compte (identifiant et mot de
passe initial, qu'il pourra changer dans « Mon compte »).

Le Mac et le Pi ont chacun leurs comptes : il faut créer l'Amiral sur chacun.

## Premier Amiral

Tant qu'aucun compte n'existe, chaque fiche équipier propose « Devenir Amiral ».
Le faire **tout de suite** après la mise à jour, sur le Mac puis sur le Pi :
jusque-là, n'importe qui sur le wifi du bord pourrait le faire à votre place.

Un **code de secours** s'affiche alors, une seule fois. Le noter sur papier et le
garder à bord.

## Mot de passe de l'Amiral oublié

Page de connexion › « Amiral : mot de passe oublié ? », puis le code de secours.
Le code utilisé ne vaut plus ; un nouveau s'affiche, à noter à la place de l'ancien.

## Amiral sans mot de passe ni code de secours

Dernier recours, depuis le terminal du Mac (le Pi doit être sur le même réseau) :

```bash
ssh -t pi@nautibook.local "cd ~/NautiBook && .venv/bin/python reset_admiral.py"
```

(La même ligne, avec un bouton « Copier », est dans l'Aide › « Mot de passe
oublié ».) Elle demande d'abord le mot de passe du Pi lui-même, puis le nouveau
mot de passe de l'Amiral (deux fois), et affiche un nouveau code de secours à noter. Pour l'Amiral du Mac, même script, lancé dans le dossier
du projet sur le Mac, sans la ligne `ssh`.

Un autre équipier qui a oublié son mot de passe : l'Amiral le réinitialise depuis
sa fiche (« Réinitialiser son mot de passe »).
