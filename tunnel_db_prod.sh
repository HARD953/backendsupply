#!/bin/sh
# Ouvre un tunnel SSH vers le PostgreSQL du serveur de production.
# La base distante (port 5432 sur le serveur) devient accessible en local sur le port 5433.
# Laisser ce terminal ouvert tant que le backend local doit utiliser la base en ligne.
#
# Usage : ./tunnel_db_prod.sh utilisateur@adresse_du_serveur
set -e
if [ -z "$1" ]; then
  echo "Usage : $0 utilisateur@adresse_du_serveur" >&2
  exit 1
fi
echo "Tunnel ouvert : localhost:5433 -> $1:5432 (Ctrl-C pour fermer)"
exec ssh -N -L 5433:localhost:5432 "$1"
