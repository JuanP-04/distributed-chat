-- KEYS[1] = rooms
-- KEYS[2] = room:{id}
--
-- ARGV[1] = room_id
-- ARGV[2] = name
-- ARGV[3] = created_at

-- id já usado: devolve 0 e o serviço sorteia outro (sem sobrescrever a sala existente)
if redis.call("ZSCORE", KEYS[1], ARGV[1]) or redis.call("EXISTS", KEYS[2]) == 1 then
    return 0
end

redis.call("HSET", KEYS[2], "name", ARGV[2], "created_at", ARGV[3])
redis.call("ZADD", KEYS[1], tonumber(ARGV[3]), ARGV[1])

return 1
