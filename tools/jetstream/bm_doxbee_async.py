"""
Async control flow with nothing behind it: 10,000 concurrent runs (asyncio tasks, gathered) of
doxbee, a file upload's sequence of awaited database and blob-store calls (put the blob, look
up the file, insert a version, create the file, link it, update it, commit, or roll back on an
error) against fake objects whose async methods do nothing. Each iteration has its own event
loop.

Python port of JetStream 3's doxbee-async (workloads/doxbee-async/doxbee-async.js), originally
from Gorgi Kosev's bluebird-style promise benchmarks (doxbee-sequential), adapted by Benedikt
Meurer (Google); licences in licenses/doxbee_async.txt.
"""

import asyncio

import pyperf


# fakes-async.js
async def dummy_1(self):
    pass


async def dummy_2(self, a):
    pass


class Queryish:
    """a queryish object with all kinds of functions"""
    all = dummy_1
    exec = dummy_1
    exec_within = dummy_2
    get = dummy_1


def queryish(*args):
    return Queryish()


class Uuid:
    def v1(self):
        return None


uuid = Uuid()

user_account = {"id": 1}

account = {}


class Blob:
    put = dummy_2


class BlobManager:
    def create(self, account):
        return Blob()


blob_manager = BlobManager()

cq_queryish = queryish()


class Self:
    def by_uuid_or_path(self, x):
        return queryish()

    async def create_query(self, x, y):
        return cq_queryish


self_ = Self()


class File:
    insert = staticmethod(queryish)
    where_update = staticmethod(queryish)


class FileVersion:
    insert = staticmethod(queryish)


class Version:
    @staticmethod
    def create_hash(v):
        return 1

    insert = staticmethod(queryish)


class Transaction:
    commit = dummy_1
    rollback = dummy_1


class Db:
    def begin(self):
        return Transaction()


db = Db()


# doxbee-async.js
async def doxbee(stream, id_or_path):
    blob = blob_manager.create(account)
    tx = db.begin()

    try:
        blob_id = await blob.put(stream)
        file = await self_.by_uuid_or_path(id_or_path).get()
        previous_id = file["version"] if file else None
        version = {
            "userAccountId": user_account["id"],
            "blobId": blob_id,
            "creatorId": user_account["id"],
            "previousId": previous_id,
        }
        version["id"] = Version.create_hash(version)
        await Version.insert(version).exec_within(tx)

        if not file:
            split_path = id_or_path.split("/")
            file_name = split_path[len(split_path) - 1]
            file_id = uuid.v1()
            q = await self_.create_query(id_or_path, {
                "id": file_id,
                "userAccountId": user_account["id"],
                "name": file_name,
                "version": version["id"],
            })
            await q.exec_within(tx)
        else:
            file_id = file["id"]
        await FileVersion.insert({
            "fileId": file_id,
            "versionId": version["id"],
        }).exec_within(tx)

        await File.where_update(
            {"id": file_id},
            {"version": version["id"]},
        ).exec_within(tx)
        await tx.commit()
    except BaseException:
        await tx.rollback()
        raise


async def run_iteration():
    promises = [None] * 10000
    for i in range(10000):
        promises[i] = doxbee(i, "foo")
    return await asyncio.gather(*promises)


def run_one_iteration():
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(run_iteration())
    finally:
        loop.close()


def check(results):
    # the original has no check; every run must have finished, returning nothing
    assert len(results) == 10000 and results.count(None) == 10000


def bench(loops):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration()
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'JetStream 3 doxbee-async: 10,000 concurrent fake async uploads'
    runner.bench_time_func('doxbee_async', bench)
