from tinyweb.orm import Field, Model


class Note(Model):
    title = Field(str)
    done = Field(bool, default=False)


def test_orm():
    Model.connect(":memory:")
    Note.create_table()

    first = Note.create(title="Купить хлеб")
    second = Note.create(title="Прочитать конспект")
    third = Note.create(title="Сдать работу", done=True)
    assert first.id is not None
    assert first.done is False
    assert Note.get(third.id).done is True
    assert Note.get(first.id).to_dict() == {
        "id": first.id, "title": "Купить хлеб", "done": False
    }
    assert {note.id for note in Note.all()} == {first.id, second.id, third.id}
    assert {note.id for note in Note.filter(done=False)} == {first.id, second.id}
    assert [note.id for note in Note.filter(title=first.title, done=False)] == [first.id]

    try:
        Note.filter(unknown=True)
    except ValueError:
        pass
    else:
        assert False, "Неизвестное поле должно вызвать ValueError"

    first.title = "Купить молоко"
    first.done = True
    first.save()
    assert Note.get(first.id).to_dict() == first.to_dict()
    assert [note.id for note in Note.filter(done=False)] == [second.id]

    second.delete()
    assert Note.get(second.id) is None
    assert {note.id for note in Note.all()} == {first.id, third.id}
    print("Все проверки ORM прошли")


if __name__ == "__main__":
    test_orm()
