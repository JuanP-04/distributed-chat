-- KEYS[1] = room:{id}:seq
-- KEYS[2] = room:{id}:history
-- KEYS[3] = idem:{room}:{key} (string vazia se não houver header)
-- KEYS[4] = rooms
--
-- ARGV[1] = room_id
-- ARGV[2] = user
-- ARGV[3] = text
-- ARGV[4] = history_size
-- ARGV[5] = body_hash
-- ARGV[6] = idempotency_ttl
-- ARGV[7] = channel (room:{id}:events)

if not redis.call("ZSCORE", KEYS[4], ARGV[1]) then
    return {"NOT_FOUND", ""} -- sala não existe
end

if KEYS[3] ~= "" then
    local existing = redis.call("GET", KEYS[3])
    if existing then
        local parsed = cjson.decode(existing)
        if parsed.body_hash == ARGV[5] then
            return {"REPLAY", cjson.encode(parsed.message)}
        else
            return {"CONFLICT", ""}
        end
    end
end

local now = tonumber(redis.call("TIME")[1]) -- timestamp em segundos
local seq = redis.call("INCR", KEYS[1]) -- incrementa o seq da sala e retorna o valor atual

local message = {
    id = seq,
    seq = seq,
    room_id = ARGV[1],
    user = ARGV[2],
    text = ARGV[3],
    ts = now,
    deleted = false
}

local msg_json = cjson.encode(message)
local history_size = tonumber(ARGV[4])

redis.call("ZADD", KEYS[2], seq, msg_json) -- guarda msg no historico
redis.call("ZREMRANGEBYRANK", KEYS[2], 0, -(history_size + 1)) -- remove msgs antigas do historico

if KEYS[3] ~= "" then
    local idem_record = cjson.encode({
        body_hash = ARGV[5],
        message = message
    })
    redis.call("SET", KEYS[3], idem_record, "EX", tonumber(ARGV[6]))
end

local event_json = cjson.encode({
    type = "message",
    seq = seq,
    data = message
})
redis.call("PUBLISH", ARGV[7], event_json) -- publica o evento

return {"CREATED", msg_json}