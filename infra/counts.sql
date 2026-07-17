\echo == staging ==
select 'staging_parcel' t, count(*) n, count(geom) with_geom from staging_parcel
union all select 'staging_cama', count(*), count(owner_name) from staging_cama;
\echo == pid overlap (parcel geometry present for cama rows) ==
select count(*) as cama_with_geometry
from staging_cama c join staging_parcel p on p.parcel_id = c.parcel_id
where p.geom is not null;
\echo == land use top ==
select land_use_code, count(*) from staging_cama group by 1 order by 2 desc limit 8;
