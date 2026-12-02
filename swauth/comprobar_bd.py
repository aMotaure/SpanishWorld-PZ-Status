"""Muestra solo la estructura y recuentos de la tabla de cuentas. Nunca imprime contrasenas."""
import sqlite3

DB = "/home/amp/.ampdata/instances/ProjectZomboid01/project-zomboid/380870/Zomboid/db/SpanishWorld.db"
SAL = "$2a$12$O/BFHoDFPrfFaNPAACmWpu"

con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
print("columnas", [r[1] for r in con.execute("pragma table_info(whitelist)")])
print("world, cuentas, bcrypt, sal_del_juego")
for fila in con.execute("select world,count(*),sum(password like '$2a$%'),sum(substr(password,1,29)=?) from whitelist group by world", (SAL,)):
    print(fila)
